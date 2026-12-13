#!/usr/bin/env python3
"""
Avvik for alle ØKT-selskaper (Nobina, Vy Buss, Boreal, ferjene …): innstilte, delvis innstilte og ekstra turer.

Enturs GTFS-RT-strøm har ikke innstillinger med, så vi leser SIRI-ET direkte
(https://api.entur.io/realtime/v1/rest/et?datasetId=OST). Strømmen viser bare turer i
et tidsvindu rundt nå, så vi spør ofte og tar vare på alt vi ser gjennom dagen.

Med requestorId får vi hele strømmen første gang og deretter bare endringene.
Resultatet lagres i data/avvik/ÅÅÅÅ-MM-DD.csv (én rad per tur).
"""
import csv
import json
import re
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"
MAPPE = DATA / "avvik"
NAVNEFIL = DATA / "meta" / "stoppnavn.json"
CLIENT_NAME = "privat-ostfold-busslogger-github"
import operatorer
ET_URL = "https://api.entur.io/realtime/v1/rest/et?datasetId=OST&requestorId=" + str(uuid.uuid4())
JP_URL = "https://api.entur.io/journey-planner/v3/graphql"
FELT = ["journey_key", "dato", "linje", "avgang", "ankomst", "fra", "til", "type",
        "stopp_innstilt", "stopp_totalt", "registrert", "forste_sett", "sist_sett", "operator"]
AVVIK = ("innstilt", "delvis", "ekstra")

_dager = {}        # dato -> {journey_key: rad}
_endret = set()
_mangler = {}      # journey_key -> (dato, fra-quay, til-quay) som venter på stoppnavn
_navn = None


def _ln(tag):
    return tag.rsplit("}", 1)[-1]


def _barn(el, navn):
    if el is None:
        return None
    for c in el:
        if _ln(c.tag) == navn:
            return c
    return None


def _tekst(el, navn):
    c = _barn(el, navn)
    return (c.text or "").strip() if c is not None else ""


def _hhmm(iso):
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().strftime("%H:%M")
    except ValueError:
        return iso[11:16]


def _hent(url, data=None, json_body=False):
    hode = {"ET-Client-Name": CLIENT_NAME}
    if json_body:
        hode["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hode)
    with urllib.request.urlopen(req, timeout=90) as r:
        return r.read()


def stoppnavn():
    global _navn
    if _navn is None:
        try:
            _navn = json.loads(NAVNEFIL.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _navn = {}
    return _navn


def _slå_opp_navn(ider):
    """Henter navn på holdeplasser (NSR:Quay:…) fra Enturs reiseplanlegger, i puljer."""
    navn = stoppnavn()
    nye = [i for i in sorted(set(ider)) if i and i not in navn]
    for k in range(0, len(nye), 100):
        body = json.dumps({"query": "query($ids:[String]){ quays(ids:$ids){ id name } }",
                           "variables": {"ids": nye[k:k + 100]}}).encode()
        try:
            svar = json.loads(_hent(JP_URL, body, json_body=True))
            for q in (svar.get("data") or {}).get("quays") or []:
                if q and q.get("id") and q.get("name"):
                    navn[q["id"]] = q["name"]
        except Exception as e:
            print("  Stoppnavn feilet:", e)
            return
    if nye:
        NAVNEFIL.parent.mkdir(parents=True, exist_ok=True)
        NAVNEFIL.write_text(json.dumps(navn, ensure_ascii=False, sort_keys=True, indent=0), encoding="utf-8")


def dag(dato):
    if dato not in _dager:
        rader = {}
        f = MAPPE / f"{dato}.csv"
        if f.exists():
            with f.open(encoding="utf-8") as fh:
                for r in csv.DictReader(fh):
                    rader[r["journey_key"]] = r
        _dager[dato] = rader
    return _dager[dato]


def _kall(v):
    ut = []
    for beholder in ("RecordedCalls", "EstimatedCalls"):
        for c in _barn(v, beholder) or []:
            if _ln(c.tag) not in ("RecordedCall", "EstimatedCall"):
                continue
            try:
                orden = int(_tekst(c, "Order") or 0)
            except ValueError:
                orden = 0
            ut.append({"orden": orden, "quay": _tekst(c, "StopPointRef"),
                       "avg": _tekst(c, "AimedDepartureTime"), "ank": _tekst(c, "AimedArrivalTime"),
                       "innstilt": _tekst(c, "Cancellation") == "true",
                       "mot": _tekst(c, "DestinationDisplay")})
    return sorted(ut, key=lambda c: c["orden"])


def _behandle(v, na):
    fvj = _barn(v, "FramedVehicleJourneyRef")
    dato = _tekst(fvj, "DataFrameRef")
    sj = _tekst(fvj, "DatedVehicleJourneyRef") or _tekst(v, "DatedVehicleJourneyRef") \
        or _tekst(v, "EstimatedVehicleJourneyCode")
    kall = _kall(v)
    if not sj or not kall:
        return 0
    if not dato:
        dato = (kall[0]["avg"] or kall[0]["ank"])[:10]
    m = re.search(r"ServiceJourney:([^_:]+)_", sj)
    linje = m.group(1) if m else _tekst(v, "LineRef").rsplit(":", 1)[-1].rsplit("_", 1)[-1]
    selskap = operatorer.fra_ref(_tekst(v, "OperatorRef"), "OST", linje)
    n_inn = sum(c["innstilt"] for c in kall)
    hel = _tekst(v, "Cancellation") == "true" or n_inn == len(kall)
    ekstra = _tekst(v, "ExtraJourney") == "true"
    typ = "innstilt" if hel else "delvis" if n_inn else "ekstra" if ekstra else ""
    nøkkel = f"{sj}|{dato}"
    rader = dag(dato)
    gammel = rader.get(nøkkel)
    if not typ:
        # Turen er ikke (lenger) et avvik. Var den registrert som innstilt, er innstillingen opphevet.
        if gammel and gammel.get("type") in ("innstilt", "delvis"):
            gammel["type"], gammel["sist_sett"] = "opphevet", na
            _endret.add(dato)
        return 0
    r = gammel or {"journey_key": nøkkel, "dato": dato, "forste_sett": na}
    r.update({"linje": linje, "avgang": _hhmm(kall[0]["avg"] or kall[0]["ank"]),
              "ankomst": _hhmm(kall[-1]["ank"] or kall[-1]["avg"]), "type": typ,
              "stopp_innstilt": str(n_inn), "stopp_totalt": str(len(kall)),
              "registrert": _tekst(v, "RecordedAtTime")[:16], "sist_sett": na, "operator": selskap})
    navn = stoppnavn()
    r["fra"] = navn.get(kall[0]["quay"], r.get("fra", ""))
    r["til"] = navn.get(kall[-1]["quay"], r.get("til", "")) or kall[0]["mot"]
    if kall[0]["quay"] not in navn or kall[-1]["quay"] not in navn:
        _mangler[nøkkel] = (dato, kall[0]["quay"], kall[-1]["quay"])
    rader[nøkkel] = r
    _endret.add(dato)
    return 1


def hent():
    """Leser nye ET-data og oppdaterer dagens avvik. Returnerer antall avvik som ble sett nå."""
    na = datetime.now().astimezone().isoformat(timespec="seconds")
    sett = 0
    for _ in range(20):                     # MoreData: hent videre til strømmen er tom
        rot = ET.fromstring(_hent(ET_URL))
        for v in rot.iter():
            if _ln(v.tag) == "EstimatedVehicleJourney":
                sett += _behandle(v, na)
        mer = next((e.text for e in rot.iter() if _ln(e.tag) == "MoreData"), "false")
        if (mer or "").strip() != "true":
            break
    if _mangler:
        _slå_opp_navn([q for _, a, b in _mangler.values() for q in (a, b)])
        navn = stoppnavn()
        for nøkkel, (dato, a, b) in list(_mangler.items()):
            r = dag(dato).get(nøkkel)
            if r is None:
                _mangler.pop(nøkkel)
                continue
            if a in navn:
                r["fra"] = navn[a]
            if b in navn:
                r["til"] = navn[b]
            _endret.add(dato)
            if a in navn and b in navn:
                _mangler.pop(nøkkel)
    return sett


def lagre():
    MAPPE.mkdir(parents=True, exist_ok=True)
    for dato in sorted(_endret):
        rader = sorted(_dager[dato].values(), key=lambda r: (r.get("avgang") or "", r.get("linje") or ""))
        tmp = MAPPE / f"{dato}.csv.tmp"
        with tmp.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=FELT, extrasaction="ignore")
            w.writeheader()
            w.writerows(rader)
        tmp.replace(MAPPE / f"{dato}.csv")
    _endret.clear()


def oppsummering():
    ut = []
    for dato, rader in sorted(_dager.items()):
        n = sum(1 for r in rader.values() if r.get("type") == "innstilt")
        d = sum(1 for r in rader.values() if r.get("type") == "delvis")
        if n or d:
            ut.append(f"{dato}: {n} innstilt, {d} delvis")
    return "; ".join(ut)


if __name__ == "__main__":
    print("Avvik sett nå:", hent())
    lagre()
    print(oppsummering())
