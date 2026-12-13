#!/usr/bin/env python3
"""
Henter Enturs arkiv over gjennomførte turer (SIRI-ET) for Østfold og lager én
oppsummeringsrad per tur for alle ØKT-selskaper (Nobina, Vy Buss, Boreal, ferjene …): planlagt og faktisk avgang/ankomst, forsinkelser
og om turen ble innstilt. Lagres i data/arkiv/ÅÅÅÅ-MM-DD.csv.

Entur legger ut gårsdagens fil ca. kl. 07 hver morgen, og har dagsfiler for de
siste 62 dagene. Første kjøring henter alle som mangler.

Bruk:  python3 arkiv.py            (henter de siste 62 dagene som mangler)
       python3 arkiv.py --dager 7
Kun Python standardbibliotek.
"""
import argparse
import csv
import json
import gzip
import io
import re
import sys
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

BUCKET = "https://storage.googleapis.com/siri_et_files_data-entur-no"
KILDE = "OST"                     # Østfold kollektivtrafikk
import operatorer
UT = Path(__file__).resolve().parent / "data" / "arkiv"
STREKNING = UT.parent / "strekning"           # tapt/vunnet tid mellom holdeplasser, per dag
STOPPFIL = UT.parent / "meta" / "stopp.json"  # quay -> [navn, lat, lon]
JP_URL = "https://api.entur.io/journey-planner/v3/graphql"
S_FELT = ["linje", "fra", "til", "periode", "dagtype", "n", "sum_tapt", "sum_plan", "n_sent"]
STOPP_KOLONNER = ["stopPointRef", "stopPointId", "quayRef", "quayId", "stopId", "stop_point_ref"]
FELT = ["journey_key", "dato", "linje", "retning", "avgang_plan", "avgang_faktisk", "ankomst_plan",
        "ankomst_faktisk", "avgang_forsinkelse", "ankomst_forsinkelse", "maks_forsinkelse",
        "innstilt", "ekstratur", "antall_stopp", "start", "slutt", "operator"]

VERSJON = "3"   # økes når beregningen endres, så alle dager regnes ut på nytt (3: alle selskaper)

csv.field_size_limit(10_000_000)


def hent(url):
    req = urllib.request.Request(url, headers={"User-Agent": "busslogg-arkiv"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def filer_for(dato):
    xml = hent(f"{BUCKET}/?prefix=siri-et/daily/{dato}/{KILDE}/").decode()
    return re.findall(r"<Key>([^<]+\.csv\.gz)</Key>", xml)


def tid(s):
    """'2026-12-01 10:40:17 UTC' -> datetime (UTC, naiv) eller None."""
    if not s:
        return None
    try:
        return datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def lokal(dt):
    """UTC-naiv datetime -> lokal ISO-tid (Europe/Oslo via TZ i miljøet)."""
    if dt is None:
        return ""
    from datetime import timezone
    return dt.replace(tzinfo=timezone.utc).astimezone().isoformat(timespec="seconds")


def sek(a, b):
    return int((a - b).total_seconds()) if a and b else None


def oppsummer(rader):
    rader.sort(key=lambda r: int(r["sequenceNr"] or 0))
    f, s = rader[0], rader[-1]
    sj = f["serviceJourneyId"]
    m = re.search(r"ServiceJourney:([^_]+)_", sj)
    linje = m.group(1) if m else f["lineRef"].rsplit("_", 1)[-1]
    innstilt = f["journeyCancellation"] == "true" or all(r["stopCancellation"] == "true" for r in rader)

    # Bruk bare holdeplasser bussen faktisk har passert (estimated=false). Siste holdeplass er
    # ofte bare estimert, og kan da være forskjøvet med en hel time i Enturs data.
    passert = [r for r in rader if r["estimated"] != "true" and r["stopCancellation"] != "true"]
    med_ankomst = [r for r in passert if r["arrivalTime"] and r["aimedArrivalTime"]]
    s = med_ankomst[-1] if med_ankomst else s
    a_plan, a_fakt = tid(f["aimedDepartureTime"]), tid(f["departureTime"])
    k_plan, k_fakt = tid(s["aimedArrivalTime"]), tid(s["arrivalTime"])
    if not med_ankomst:
        k_fakt = None
    if f["estimated"] == "true":
        a_fakt = None
    maks = None
    if not innstilt:
        for r in passert:
            for p, x in (("aimedArrivalTime", "arrivalTime"), ("aimedDepartureTime", "departureTime")):
                d = sek(tid(r[x]), tid(r[p]))
                if d is not None and (maks is None or d > maks):
                    maks = d
    return {
        "journey_key": f"{sj}|{f['operatingDate']}",
        "dato": f["operatingDate"], "linje": linje, "retning": f["directionRef"],
        "avgang_plan": lokal(a_plan), "avgang_faktisk": "" if innstilt else lokal(a_fakt),
        "ankomst_plan": lokal(k_plan), "ankomst_faktisk": "" if innstilt else lokal(k_fakt),
        "avgang_forsinkelse": "" if innstilt else sek(a_fakt, a_plan),
        "ankomst_forsinkelse": "" if innstilt else sek(k_fakt, k_plan),
        "maks_forsinkelse": "" if maks is None else maks,
        "innstilt": "1" if innstilt else "0",
        "ekstratur": "1" if f["extraJourney"] == "true" else "0",
        "antall_stopp": len(rader),
        "start": lokal(a_fakt if a_fakt and not innstilt else a_plan),
        "slutt": lokal(k_fakt if k_fakt and not innstilt else tid(rader[-1]["aimedArrivalTime"])),
        "operator": operatorer.fra_ref(f.get("operatorRef") or "", "OST", linje),
    }


def periode(dt_lokal):
    h = dt_lokal.hour
    if 6 <= h < 9:
        return "morgen"
    if 9 <= h < 14:
        return "dag"
    if 14 <= h < 18:
        return "ettermiddag"
    return "kveld"


def lokal_dt(dt):
    from datetime import timezone
    return dt.replace(tzinfo=timezone.utc).astimezone()


def strekninger(rader, kol, samle):
    """Legger tapt tid mellom hver passerte holdeplass i turen til i samle[(linje, fra, til, periode, dagtype)]."""
    rader = sorted(rader, key=lambda r: int(r["sequenceNr"] or 0))
    f = rader[0]
    if f["journeyCancellation"] == "true":
        return
    m = re.search(r"ServiceJourney:([^_]+)_", f["serviceJourneyId"])
    linje = m.group(1) if m else f["lineRef"].rsplit("_", 1)[-1]
    passert = [r for r in rader if r["estimated"] != "true" and r["stopCancellation"] != "true" and r.get(kol)]
    for a, b in zip(passert, passert[1:]):
        if int(b["sequenceNr"] or 0) != int(a["sequenceNr"] or 0) + 1:
            continue                                   # hopper over innstilte stopp mellom
        a_plan, a_fakt = tid(a["aimedDepartureTime"]), tid(a["departureTime"])
        b_plan = tid(b["aimedArrivalTime"]) or tid(b["aimedDepartureTime"])
        b_fakt = tid(b["arrivalTime"]) or tid(b["departureTime"])
        if not (a_plan and a_fakt and b_plan and b_fakt):
            continue
        plan, fakt = sek(b_plan, a_plan), sek(b_fakt, a_fakt)
        if plan is None or fakt is None or plan < 0 or fakt < 0 or plan > 3600:
            continue
        tapt = fakt - plan
        if abs(tapt) > 900:                            # åpenbare datafeil
            continue
        lt = lokal_dt(a_plan)
        k = (linje, a[kol], b[kol], periode(lt), "helg" if lt.weekday() >= 5 else "hverdag")
        x = samle.setdefault(k, [0, 0, 0, 0])
        x[0] += 1; x[1] += tapt; x[2] += plan; x[3] += tapt > 60


def finn_stoppkolonne(felt):
    for k in STOPP_KOLONNER:
        if k in felt:
            return k
    for k in felt:
        lk = k.lower()
        if "stop" in lk and ("ref" in lk or "id" in lk) and "cancel" not in lk:
            return k
    return None


def behandle(dato):
    filer = filer_for(dato)
    if not filer:
        return None
    turer, kol = {}, None
    for key in filer:
        data = gzip.decompress(hent(f"{BUCKET}/{key}"))
        les = csv.DictReader(io.StringIO(data.decode("utf-8")))
        if kol is None:
            kol = finn_stoppkolonne(les.fieldnames or [])
            meta = UT.parent / "meta"
            meta.mkdir(parents=True, exist_ok=True)
            (meta / "arkiv_kolonner.txt").write_text(",".join(les.fieldnames or []) + f"\nstopp: {kol}\n")
        for r in les:
            if (r.get("serviceJourneyId") or "").startswith("OST:"):      # alle ØKT-turer, alle selskaper
                turer.setdefault(r["serviceJourneyId"], []).append(r)
    ut = sorted((oppsummer(v) for v in turer.values()),
                key=lambda x: (int(x["linje"]) if x["linje"].isdigit() else 999, x["avgang_plan"]))
    UT.mkdir(parents=True, exist_ok=True)
    with (UT / f"{dato}.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FELT)
        w.writeheader()
        w.writerows(ut)
    samle = {}
    if kol:          # finnes ikke holdeplasskolonnen, lagres en tom fil så dagen ikke lastes ned igjen
        for v in turer.values():
            try:
                strekninger(v, kol, samle)
            except (ValueError, KeyError):
                continue
    STREKNING.mkdir(parents=True, exist_ok=True)
    with (STREKNING / f"{dato}.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(S_FELT)
        for k, x in sorted(samle.items()):
            w.writerow([*k, *x])
    return len(ut)


def oppdater_stopp():
    """Henter navn og koordinater for holdeplasser som brukes i strekningsfilene."""
    try:
        kjent = json.loads(STOPPFIL.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        kjent = {}
    trengs = set()
    for p in STREKNING.glob("????-??-??.csv"):
        with p.open(encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                trengs.add(r["fra"]); trengs.add(r["til"])
    mangler = sorted(i for i in trengs - set(kjent) if i.startswith("NSR:Quay:"))
    for i in range(0, len(mangler), 200):
        body = json.dumps({"query": "query($ids:[String]){ quays(ids:$ids){ id name latitude longitude stopPlace{ id } } }",
                           "variables": {"ids": mangler[i:i + 200]}}).encode()
        req = urllib.request.Request(JP_URL, data=body, headers={
            "Content-Type": "application/json", "ET-Client-Name": "ulrikboyn-busslogg"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                svar = json.loads(r.read())
        except Exception as e:
            print("stoppoppslag feilet:", e, file=sys.stderr)
            break
        for q in (svar.get("data") or {}).get("quays") or []:
            if q and q.get("latitude"):
                kjent[q["id"]] = [q["name"], round(q["latitude"], 5), round(q["longitude"], 5),
                                  (q.get("stopPlace") or {}).get("id", "")]
    STOPPFIL.parent.mkdir(parents=True, exist_ok=True)
    STOPPFIL.write_text(json.dumps(kjent, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"stopp: {len(kjent)} kjente, {len(mangler)} manglet")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--dager", type=int, default=62)
    p.add_argument("--ingen-strekning", dest="strekning", action="store_false",
                   help="ikke hent dager på nytt bare for å lage strekningsfiler")
    a = p.parse_args()
    i_dag = date.today()
    vfil = UT / "VERSJON"
    paa_nytt = not vfil.exists() or vfil.read_text().strip() != VERSJON
    if paa_nytt:
        print(f"Ny beregningsversjon ({VERSJON}): regner ut alle dager på nytt")
    for n in range(1, a.dager + 1):
        dato = (i_dag - timedelta(days=n)).isoformat()
        har_sum = (UT / f"{dato}.csv").exists()
        har_str = (STREKNING / f"{dato}.csv").exists()
        if har_sum and not paa_nytt and (har_str or not a.strekning):
            continue
        try:
            antall = behandle(dato)
            print(f"{dato}: {antall} turer" if antall is not None else f"{dato}: ikke publisert ennå")
        except Exception as e:
            print(f"{dato}: feil: {e}", file=sys.stderr)
    UT.mkdir(parents=True, exist_ok=True)
    vfil.write_text(VERSJON + "\n")
    try:
        oppdater_stopp()
    except Exception as e:
        print("stopp feilet:", e, file=sys.stderr)


if __name__ == "__main__":
    main()
