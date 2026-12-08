#!/usr/bin/env python3
"""
Busslogger for GitHub Actions - Nobina i Østfold.

Henter sanntidsdata fra Entur hvert 30. sekund i VARIGHET_MIN minutter, og lagrer
hvilken buss som kjører hvilken tur i data/ÅÅÅÅ-MM-DD.csv (én fil per dag).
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
from oppsett import UTELATTE_LINJER   # linjer med innleide busser (f.eks. 197): ingen varsler

# "alle" = alle Nobina-busser (alle linjer, også skoleruter). Ellers en kommaseparert liste med linjer.
LINJER = os.environ.get("LINJER", "alle").split(",")
VARIGHET = int(os.environ.get("VARIGHET_MIN", "25")) * 60
INTERVALL = 30
API_URL = "https://api.entur.io/realtime/v2/vehicles/graphql"
CLIENT_NAME = "privat-ostfold-busslogger-github"
ROT = Path(__file__).resolve().parent
DATA = ROT / "data"
FELT = ["journey_key", "buss_nr", "dato", "linje", "avgang", "fra", "til",
        "forste_sett", "sist_sett", "siste_forsinkelse", "maks_forsinkelse", "ant_obs", "ankomst"]
FERDIG_MARGIN = 20 * 60   # sekunder etter (planlagt ankomst + forsinkelse) før en tur regnes som ferdig
MAKS_FORSINKELSE = 45 * 60   # en fastlåst buss kan melde absurde forsinkelser; regn maks 45 min
MAKS_TURTID = int(2.5 * 3600)  # uten kjent ankomst: en tur regnes som ferdig 2,5 t etter avgang (+ forsinkelse)

Q_VEHICLES = """{ vehicles(codespaceId: "OST", maxDataAge: "PT10M") {
  vehicleId line { publicCode } serviceJourney { id date }
  datedServiceJourney { id operatingDay } destinationName delay
} }"""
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


NOBINA = re.compile(r"(^|:)254_")   # Nobina sin operatørkode i kjøretøy-ID-en


def er_nobina(vid):
    """Nobina-busser med norsk nummer (…_NO1587) og lånte/innleide busser med annen ID (…254_xxx)."""
    return bool(re.search(r"_NO\d+$", vid or "") or NOBINA.search(vid or ""))


def kort_nr(vid):
    m = re.search(r"_NO(\d+)$", vid or "") or re.search(r"_x0020_(\d+)$", vid or "")
    if m:
        return m.group(1)
    rest = NOBINA.split(vid or "")[-1] if NOBINA.search(vid or "") else (vid or "").split(":")[-1]
    return re.sub(r"[^A-Za-z0-9-]", "", rest) or (vid or "")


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


def poll():
    alle = gql(Q_VEHICLES)["vehicles"] or []
    if LINJER == ["alle"]:
        busser = [v for v in alle if er_nobina(v.get("vehicleId")) and jkey(v)
                  and (v.get("line") or {}).get("publicCode")]
    else:
        busser = [v for v in alle if (v.get("line") or {}).get("publicCode") in LINJER and v.get("vehicleId") and jkey(v)]
    hent_info(busser)
    naa = datetime.now().astimezone()
    na = naa.isoformat(timespec="seconds")
    ferdige = 0
    for v in busser:
        k, nr = jkey(v), kort_nr(v["vehicleId"])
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
            if not any(n == nr for (_, n) in rader):
                varsler.buss_ute(nr, v["line"]["publicCode"], avg, v.get("destinationName") or "", dato)
            rader[(k, nr)] = {"journey_key": k, "buss_nr": nr, "dato": dato, "linje": v["line"]["publicCode"],
                              "avgang": avg, "fra": fra, "til": v.get("destinationName") or "",
                              "forste_sett": na, "sist_sett": na, "siste_forsinkelse": fd,
                              "maks_forsinkelse": fd, "ant_obs": 1, "ankomst": ank_txt}
        else:
            r["sist_sett"] = na
            r["siste_forsinkelse"] = fd
            r["maks_forsinkelse"] = max(int(r.get("maks_forsinkelse") or fd), fd)
            r["ant_obs"] = int(r.get("ant_obs") or 0) + 1
            if not r.get("avgang") and avg:
                r["avgang"], r["fra"] = avg, fra
            if not r.get("ankomst") and ank_txt:
                r["ankomst"] = ank_txt
        endret.add(dato)
        if fd >= varsler.GRENSE_FORSINKELSE:
            rad = rader[(k, nr)]
            varsler.forsinket(k, nr, rad["linje"], rad.get("avgang"), rad.get("fra"), rad.get("til"), fd, dato)
    if ferdige:
        print(f"  {ferdige} busser hang igjen på ferdige turer og ble hoppet over")
    return len(busser) - ferdige


def lagre():
    DATA.mkdir(exist_ok=True)
    for dato in sorted(endret):
        rader = sorted(dager[dato].values(), key=lambda r: (
            int(r["linje"]) if str(r["linje"]).isdigit() else 999, r["forste_sett"]))
        tmp = DATA / f"{dato}.csv.tmp"
        with tmp.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=FELT)
            w.writeheader()
            w.writerows(rader)
        tmp.replace(DATA / f"{dato}.csv")
    endret.clear()
    varsler.lagre()


def varsle_avvik():
    """Push-varsel for innstilte og delvis innstilte turer som ikke har gått ennå."""
    for dato, rader in avvik._dager.items():
        for r in rader.values():
            if r.get("type") in ("innstilt", "delvis") and r.get("linje") not in UTELATTE_LINJER:
                varsler.innstilt(r["journey_key"], r.get("linje", ""), r.get("avgang", ""), r.get("fra", ""),
                                 r.get("til", ""), dato, r["type"], r.get("stopp_innstilt"), r.get("stopp_totalt"))
    # ØKTs meldinger om turer som ikke finnes i SIRI-ET (samme linje og avgang = samme tur)
    for dato, rader in okt._dager.items():
        har = {(r.get("linje"), r.get("avgang")) for r in avvik._dager.get(dato, {}).values()}
        for r in rader.values():
            if (r["linje"], r["avgang"]) not in har and r["linje"] not in UTELATTE_LINJER:
                varsler.innstilt("okt:" + r["id"], r["linje"], r["avgang"], r["fra"], "", dato, r["type"], None, None)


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
            print(f"{datetime.now():%H:%M:%S} {n} busser")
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
