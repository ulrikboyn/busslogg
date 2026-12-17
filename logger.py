#!/usr/bin/env python3
"""
Kollektivlogger for GitHub Actions - alle selskaper i Østfold.

Henter sanntidsdata fra Entur hvert 30. sekund i VARIGHET_MIN minutter, og lagrer
hvilket kjøretøy som kjører hvilken tur i data/ÅÅÅÅ-MM-DD.csv (én fil per dag):
alle ØKT-busser og -ferjer (Nobina, Vy Buss, Boreal, …) og tog, Bastø-fergen og
ekspressbusser mens de er i Østfold. Se operatorer.py for selskapene og numrene.
Kjøres automatisk av .github/workflows/logg.yml. Kun Python standardbibliotek.
"""
import csv
import json
import os
import re
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

import avvik   # innstilte/delvis innstilte/ekstra turer fra SIRI-ET
import varsler # push-varsler via ntfy
import vaer    # været time for time (Open-Meteo)
import okt     # Østfold kollektivtrafikks meldinger om innstilte turer (RSS)
import operatorer
from oppsett import UTELATTE_LINJER   # linjer med innleide busser (f.eks. 197): ingen varsler

# "alle" = alle selskaper og linjer (også skoleruter). Ellers en kommaseparert liste med linjer.
LINJER = os.environ.get("LINJER", "alle").split(",")
VARIGHET = int(os.environ.get("VARIGHET_MIN", "25")) * 60
INTERVALL = 30
API_URL = "https://api.entur.io/realtime/v2/vehicles/graphql"
JP_URL = "https://api.entur.io/journey-planner/v3/graphql"
CLIENT_NAME = "privat-ostfold-busslogger-github"
ROT = Path(__file__).resolve().parent
DATA = ROT / "data"
FELT = ["journey_key", "buss_nr", "dato", "linje", "avgang", "fra", "til",
        "forste_sett", "sist_sett", "siste_forsinkelse", "maks_forsinkelse", "ant_obs", "ankomst",
        "operator", "modus"]
FERDIG_MARGIN = 20 * 60   # sekunder etter (planlagt ankomst + forsinkelse) før en tur regnes som ferdig
MAKS_FORSINKELSE = 45 * 60   # en fastlåst buss kan melde absurde forsinkelser; regn maks 45 min
MAKS_TURTID = int(2.5 * 3600)  # uten kjent ankomst: en tur regnes som ferdig 2,5 t etter avgang (+ forsinkelse)

_FELT_V = """vehicleId codespace { codespaceId } operator { operatorRef } mode
  line { publicCode lineName lineRef } serviceJourney { id date }
  datedServiceJourney { id operatingDay } destinationName delay"""
# ØKT (alle selskaper) + alt som er i rektangelet rundt Østfold (tog, Bastø, ekspressbusser)
_B = operatorer.BOKS
# Bare Nobina logges (operatorer.TATT_MED), så rektangelet (tog, ferjer, ekspressbusser) hentes ikke lenger
Q_VEHICLES = "{ ost: vehicles(codespaceId: \"OST\", maxDataAge: \"PT10M\") { " + _FELT_V + " } }"
Q_VEHICLES_ALLE = ("{ ost: vehicles(codespaceId: \"OST\", maxDataAge: \"PT10M\") { " + _FELT_V + " } "
              f"boks: vehicles(boundingBox: {{minLat: {_B['minLat']}, minLon: {_B['minLon']}, maxLat: {_B['maxLat']}, "
              f"maxLon: {_B['maxLon']}}}, maxDataAge: \"PT10M\") {{ " + _FELT_V + " } }")
Q_TIMETABLES = """query($sj: [ServiceJourneyIdAndDate]) {
  timetables(serviceJourneyIdAndDates: $sj) {
    serviceJourney { id date } calls { order aimedDepartureTime aimedArrivalTime stopPoint { name } }
  }
}"""


def gql(query, variables=None, delvis=False):
    body = json.dumps({"query": query, "variables": variables or {}}).encode()
    req = urllib.request.Request(API_URL, data=body, headers={
        "Content-Type": "application/json", "ET-Client-Name": CLIENT_NAME})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.loads(r.read())
    if data.get("errors") and not (delvis and data.get("data")):
        raise RuntimeError(data["errors"])
    return data["data"] or {}


def selskap(v):
    """Selskapsnøkkel for et kjøretøy (None = ikke med: f.eks. Ruter-busser innenfor rektangelet)."""
    cs = (v.get("codespace") or {}).get("codespaceId") or ""
    ref = (v.get("operator") or {}).get("operatorRef") or ""
    if cs == "OST":
        if re.search(r"_NO\d+$", v.get("vehicleId") or "") or re.search(r"(^|:)254_", v.get("vehicleId") or ""):
            return "nobina"
        # mangler operatorRef: ID-er som «152_x0020_1349» har selskapskoden foran (152 = Vy Buss)
        m = re.search(r"(?:^|:)(\d{3})_", v.get("vehicleId") or "")
        if not ref and m and f"OST:Operator:{m.group(1)}" in operatorer.OST_OPERATOR:
            ref = f"OST:Operator:{m.group(1)}"
        return operatorer.fra_ref(ref, cs, linje_av(v))
    return operatorer.KODEOMRADE.get(cs)


def linje_av(v):
    cs = (v.get("codespace") or {}).get("codespaceId") or "OST"
    return operatorer.linjekode((v.get("line") or {}).get("publicCode"), cs)


def hhmm(iso):
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().strftime("%H:%M")
    except (AttributeError, ValueError):
        return ""


def ankomst_tid(dato, avgang, ankomst):
    """Planlagt ankomst (HH:MM) som datetime. Turer over midnatt havner på neste dag."""
    try:
        t = datetime.fromisoformat(f"{dato}T{ankomst}:00").astimezone()
    except ValueError:
        return None
    if avgang and ankomst < avgang:
        t += timedelta(days=1)
    return t


def avgang_tid(dato, avgang):
    """Avgang (HH:MM) på driftsdøgnet som datetime. Avganger før 04:00 hører til natten etter."""
    try:
        t = datetime.fromisoformat(f"{dato}T{avgang}:00").astimezone()
    except ValueError:
        return None
    return t + timedelta(days=1) if avgang < "04:00" else t


def parse_tid(iso):
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone()
    except (AttributeError, ValueError):
        return None


def jkey(v):
    sj = v.get("serviceJourney") or {}
    if sj.get("id"):
        return f"{sj['id']}|{sj.get('date') or ''}"
    return (v.get("datedServiceJourney") or {}).get("id")


dager = {}        # dato -> {(journey_key, buss_nr): rad}
endret = set()
info = {}         # journey_key -> (avgang, fra, planlagt ankomst som datetime eller None)
forsokt = {}


def dag(dato):
    if dato not in dager:
        rader = {}
        f = DATA / f"{dato}.csv"
        if f.exists():
            with f.open(encoding="utf-8") as fh:
                for r in csv.DictReader(fh):
                    if (r.get("operator") or "nobina") not in operatorer.TATT_MED:
                        continue                          # andre selskaper logges ikke lenger
                    r["buss_nr"] = operatorer.normaliser_nr(r["buss_nr"])
                    rader[(r["journey_key"], r["buss_nr"])] = r
                    if r.get("avgang") and r.get("ankomst"):
                        info.setdefault(r["journey_key"], (r["avgang"], r.get("fra", ""),
                                                           ankomst_tid(dato, r["avgang"], r["ankomst"])))
        dager[dato] = rader
    return dager[dato]


def hent_info(busser):
    sj = []
    for v in busser:
        k = jkey(v)
        s = v.get("serviceJourney") or {}
        if k in info or forsokt.get(k, 0) >= 3 or not s.get("id"):
            continue
        forsokt[k] = forsokt.get(k, 0) + 1
        sj.append({"id": s["id"], **({"date": s["date"]} if s.get("date") else {})})
    for i in range(0, len(sj), 25):
        hent_tabeller(sj[i:i + 25])


def hent_tabeller(sj):
    """Henter rutetider for en pulje turer. Feiler puljen, prøves turene én og én,
    så én problematisk tur ikke stopper resten."""
    datoer = {x["id"]: x.get("date", "") for x in sj}
    try:
        svar = gql(Q_TIMETABLES, {"sj": sj}, delvis=True).get("timetables") or []
    except Exception as e:
        if len(sj) > 1:
            for x in sj:
                hent_tabeller([x])
        else:
            print("Avgangstider feilet for", sj[0].get("id"), e)
        return
    for t in svar:
        calls = sorted(t.get("calls") or [], key=lambda c: c.get("order") or 0)
        s = t.get("serviceJourney") or {}
        if calls and s.get("id"):
            info[f"{s['id']}|{s.get('date') or datoer.get(s['id'], '')}"] = (
                hhmm(calls[0].get("aimedDepartureTime")), (calls[0].get("stopPoint") or {}).get("name") or "",
                parse_tid(calls[-1].get("aimedArrivalTime") or calls[-1].get("aimedDepartureTime")))
    # Kjøretøy-API-et har ikke rutetider for tog og andre kodeområder. Da spør vi reiseplanleggeren.
    mangler = [x for x in sj if f"{x['id']}|{x.get('date', '')}" not in info]
    if mangler:
        hent_jp(mangler)


Q_JP = "serviceJourney(id: \"{id}\") {{ id passingTimes {{ quay {{ name }} departure {{ time }} arrival {{ time }} }} }}"


def hent_jp(sj):
    q = "{ " + " ".join(f"s{i}: " + Q_JP.format(id=x["id"]) for i, x in enumerate(sj)) + " }"
    body = json.dumps({"query": q}).encode()
    req = urllib.request.Request(JP_URL, data=body, headers={
        "Content-Type": "application/json", "ET-Client-Name": CLIENT_NAME})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read()).get("data") or {}
    except Exception as e:
        print("Reiseplanleggeren feilet:", e)
        return
    for i, x in enumerate(sj):
        p = ((data.get(f"s{i}") or {}).get("passingTimes")) or []
        if not p:
            continue
        avg = ((p[0].get("departure") or {}).get("time") or "")[:5]
        ank = ((p[-1].get("arrival") or p[-1].get("departure") or {}).get("time") or "")[:5]
        dato = x.get("date") or datetime.now().strftime("%Y-%m-%d")
        info[f"{x['id']}|{x.get('date', '')}"] = (avg, (p[0].get("quay") or {}).get("name") or "",
                                                  ankomst_tid(dato, avg, ank) if ank else None)


def poll():
    svar = gql(Q_VEHICLES, delvis=True)
    sett, alle = set(), []
    for v in (svar.get("ost") or []) + (svar.get("boks") or []):
        if v.get("vehicleId") and v["vehicleId"] not in sett:
            sett.add(v["vehicleId"])
            alle.append(v)
    busser = []
    for v in alle:
        sk = selskap(v)
        if not sk or sk not in operatorer.TATT_MED or not jkey(v) or not (v.get("line") or {}).get("publicCode"):
            continue
        if LINJER != ["alle"] and linje_av(v) not in LINJER:
            continue
        v["_selskap"], v["_linje"] = sk, linje_av(v)
        v["_modus"] = operatorer.modus_tekst(v.get("mode"))
        v["_nr"] = operatorer.kjoretoy_nr(v["vehicleId"], sk)
        operatorer.husk_linje(v["_linje"], (v.get("line") or {}).get("lineName"), sk, v["_modus"],
                              (v.get("line") or {}).get("lineRef"))
        busser.append(v)
    hent_info(busser)
    naa = datetime.now().astimezone()
    na = naa.isoformat(timespec="seconds")
    ferdige = 0
    for v in busser:
        k, nr, linje = jkey(v), v["_nr"], v["_linje"]
        dato = (v.get("serviceJourney") or {}).get("date") or \
               (v.get("datedServiceJourney") or {}).get("operatingDay") or na[:10]
        fd = round(v.get("delay") or 0)
        avg, fra, ank = info.get(k, ("", "", None))
        tidligere = dag(dato).get((k, nr)) or {}
        avg_kjent = avg or tidligere.get("avgang") or ""
        # Bussen kan bli hengende på en gammel tur etter at den er ferdig. Da oppdaterer vi ikke turen.
        ank_txt = ank.strftime("%H:%M") if ank else ""
        slakk = timedelta(seconds=min(max(fd, 0), MAKS_FORSINKELSE))
        a_tid = None if ank or not avg_kjent else avgang_tid(dato, avg_kjent)
        if (ank and naa > ank + slakk + timedelta(seconds=FERDIG_MARGIN)) or \
           (a_tid and naa > a_tid + slakk + timedelta(seconds=MAKS_TURTID)):
            ferdige += 1
            gammel = dag(dato).get((k, nr))
            if gammel is not None and not gammel.get("ankomst"):
                gammel["ankomst"] = ank_txt
                endret.add(dato)
            continue
        rader = dag(dato)
        r = rader.get((k, nr))
        if r is None:
            if not any(n == nr for (_, n) in rader) and v["_selskap"] not in ("vytog", "sj", "goahead"):
                varsler.buss_ute(nr, linje, avg, v.get("destinationName") or "", dato)
            rader[(k, nr)] = {"journey_key": k, "buss_nr": nr, "dato": dato, "linje": linje,
                              "avgang": avg, "fra": fra, "til": v.get("destinationName") or "",
                              "forste_sett": na, "sist_sett": na, "siste_forsinkelse": fd,
                              "maks_forsinkelse": fd, "ant_obs": 1, "ankomst": ank_txt,
                              "operator": v["_selskap"], "modus": v["_modus"]}
        else:
            r["sist_sett"] = na
            r["siste_forsinkelse"] = fd
            r["maks_forsinkelse"] = max(int(r.get("maks_forsinkelse") or fd), fd)
            r["ant_obs"] = int(r.get("ant_obs") or 0) + 1
            if not r.get("avgang") and avg:
                r["avgang"], r["fra"] = avg, fra
            if not r.get("ankomst") and ank_txt:
                r["ankomst"] = ank_txt
            if not r.get("operator"):
                r["operator"], r["modus"] = v["_selskap"], v["_modus"]
        endret.add(dato)
        if fd >= varsler.GRENSE_FORSINKELSE:
            rad = rader[(k, nr)]
            varsler.forsinket(k, nr, rad["linje"], rad.get("avgang"), rad.get("fra"), rad.get("til"), fd, dato)
    if ferdige:
        print(f"  {ferdige} kjøretøy hang igjen på ferdige turer og ble hoppet over")
    per = {}
    for v in busser:
        per[v["_selskap"]] = per.get(v["_selskap"], 0) + 1
    print("  " + ", ".join(f"{k} {n}" for k, n in sorted(per.items(), key=lambda x: -x[1])))
    return len(busser) - ferdige


def lagre():
    DATA.mkdir(exist_ok=True)
    for dato in sorted(endret):
        for r in dager[dato].values():          # rader fra før selskapskolonnen fantes er Nobina
            if not r.get("operator"):
                r["operator"] = operatorer.selskap_for_nr(r.get("buss_nr"))
                r["modus"] = r.get("modus") or "buss"
        rader = sorted(dager[dato].values(), key=lambda r: (
            int(r["linje"]) if str(r["linje"]).isdigit() else 999, r["linje"], r["forste_sett"]))
        tmp = DATA / f"{dato}.csv.tmp"
        with tmp.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=FELT, extrasaction="ignore")
            w.writeheader()
            w.writerows(rader)
        tmp.replace(DATA / f"{dato}.csv")
    endret.clear()
    operatorer.lagre_linjer()
    varsler.lagre()


def varsle_avvik():
    """Push-varsel for innstilte og delvis innstilte turer som ikke har gått ennå."""
    for dato, rader in avvik._dager.items():
        for r in rader.values():
            if r.get("type") in ("innstilt", "delvis") and r.get("linje") not in UTELATTE_LINJER:
                varsler.innstilt(r["journey_key"], r.get("linje", ""), r.get("avgang", ""), r.get("fra", ""),
                                 r.get("til", ""), dato, r["type"], r.get("stopp_innstilt"), r.get("stopp_totalt"),
                                 alle=(r.get("operator") or "nobina") == "nobina")
    # ØKTs meldinger om turer som ikke finnes i SIRI-ET (samme linje og avgang = samme tur)
    for dato, rader in okt._dager.items():
        har = {(r.get("linje"), r.get("avgang")) for r in avvik._dager.get(dato, {}).values()}
        for r in rader.values():
            if (r["linje"], r["avgang"]) not in har and r["linje"] not in UTELATTE_LINJER:
                varsler.innstilt("okt:" + r["id"], r["linje"], r["avgang"], r["fra"], "", dato, r["type"], None, None,
                                 alle=operatorer.fra_ref("", "OST", r["linje"]) == "nobina")


def ukesrapport():
    """Mandag fra kl. 07: send forrige ukes rapport (fra web/uke.json) én gang."""
    na = datetime.now()
    if na.weekday() != 0 or na.hour < 7:
        return
    try:
        uker = json.loads((ROT / "web" / "uke.json").read_text(encoding="utf-8"))["uker"]
    except (OSError, ValueError, KeyError):
        return
    forrige = (na - timedelta(days=7)).strftime("%G-W%V")
    uke = next((u for u in uker if u.get("uke") == forrige), None)
    varsler.ukesrapport(uke)


def main():
    slutt = time.time() + VARIGHET
    runde = 0
    while True:
        try:
            n = poll()
            lagre()
            print(f"{datetime.now():%H:%M:%S} {n} kjøretøy")
        except Exception as e:
            print(f"{datetime.now():%H:%M:%S} feil: {e}")
        if runde % 4 == 0:            # avvik (innstilte turer) fra SIRI-ET hvert 2. minutt
            try:
                n = okt.hent()
                okt.lagre()
                if n:
                    print(f"{datetime.now():%H:%M:%S} ØKT: {n} nye meldinger")
            except Exception as e:
                print(f"{datetime.now():%H:%M:%S} ØKT feilet: {e}")
            try:
                n = avvik.hent()
                avvik.lagre()
                print(f"{datetime.now():%H:%M:%S} avvik: {n} nå · {avvik.oppsummering()}")
                varsle_avvik()
                if runde == 0:
                    ukesrapport()
                varsler.lagre()
            except Exception as e:
                print(f"{datetime.now():%H:%M:%S} avvik feilet: {e}")
        if runde == 0:                # været (hentes bare når siste lagrede time er over en time gammel)
            try:
                n = vaer.hent()
                if n:
                    print(f"{datetime.now():%H:%M:%S} vær: {n} timer oppdatert")
            except Exception as e:
                print(f"{datetime.now():%H:%M:%S} vær feilet: {e}")
        runde += 1
        if time.time() + INTERVALL > slutt:
            break
        time.sleep(INTERVALL)


if __name__ == "__main__":
    main()
