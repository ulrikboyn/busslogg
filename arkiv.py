#!/usr/bin/env python3
"""
Henter Enturs arkiv over gjennomførte turer (SIRI-ET) for Østfold og lager én
oppsummeringsrad per Nobina-tur: planlagt og faktisk avgang/ankomst, forsinkelser
og om turen ble innstilt. Lagres i data/arkiv/ÅÅÅÅ-MM-DD.csv.

Entur legger ut gårsdagens fil ca. kl. 07 hver morgen, og har dagsfiler for de
siste 62 dagene. Første kjøring henter alle som mangler.

Bruk:  python3 arkiv.py            (henter de siste 62 dagene som mangler)
       python3 arkiv.py --dager 7
Kun Python standardbibliotek.
"""
import argparse
import csv
import gzip
import io
import re
import sys
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

BUCKET = "https://storage.googleapis.com/siri_et_files_data-entur-no"
KILDE = "OST"                     # Østfold kollektivtrafikk
OPERATOR = "OST:Operator:254"     # Nobina
UT = Path(__file__).resolve().parent / "data" / "arkiv"
FELT = ["journey_key", "dato", "linje", "retning", "avgang_plan", "avgang_faktisk", "ankomst_plan",
        "ankomst_faktisk", "avgang_forsinkelse", "ankomst_forsinkelse", "maks_forsinkelse",
        "innstilt", "ekstratur", "antall_stopp", "start", "slutt"]

VERSJON = "2"   # økes når beregningen endres, så alle dager regnes ut på nytt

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
    }


def behandle(dato):
    filer = filer_for(dato)
    if not filer:
        return None
    turer = {}
    for key in filer:
        data = gzip.decompress(hent(f"{BUCKET}/{key}"))
        for r in csv.DictReader(io.StringIO(data.decode("utf-8"))):
            if r.get("operatorRef") == OPERATOR and r.get("serviceJourneyId"):
                turer.setdefault(r["serviceJourneyId"], []).append(r)
    ut = sorted((oppsummer(v) for v in turer.values()),
                key=lambda x: (int(x["linje"]) if x["linje"].isdigit() else 999, x["avgang_plan"]))
    UT.mkdir(parents=True, exist_ok=True)
    with (UT / f"{dato}.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FELT)
        w.writeheader()
        w.writerows(ut)
    return len(ut)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--dager", type=int, default=62)
    a = p.parse_args()
    i_dag = date.today()
    vfil = UT / "VERSJON"
    paa_nytt = not vfil.exists() or vfil.read_text().strip() != VERSJON
    if paa_nytt:
        print(f"Ny beregningsversjon ({VERSJON}): regner ut alle dager på nytt")
    for n in range(1, a.dager + 1):
        dato = (i_dag - timedelta(days=n)).isoformat()
        if (UT / f"{dato}.csv").exists() and not paa_nytt:
            continue
        try:
            antall = behandle(dato)
            print(f"{dato}: {antall} turer" if antall is not None else f"{dato}: ikke publisert ennå")
        except Exception as e:
            print(f"{dato}: feil: {e}", file=sys.stderr)
    UT.mkdir(parents=True, exist_ok=True)
    vfil.write_text(VERSJON + "\n")


if __name__ == "__main__":
    main()
#!/usr/bin/env python3
"""
Henter Enturs arkiv over gjennomførte turer (SIRI-ET) for Østfold og lager én
oppsummeringsrad per Nobina-tur: planlagt og faktisk avgang/ankomst, forsinkelser
og om turen ble innstilt. Lagres i data/arkiv/ÅÅÅÅ-MM-DD.csv.

Entur legger ut gårsdagens fil ca. kl. 07 hver morgen, og har dagsfiler for de
siste 62 dagene. Første kjøring henter alle som mangler.

Bruk:  python3 arkiv.py            (henter de siste 62 dagene som mangler)
       python3 arkiv.py --dager 7
Kun Python standardbibliotek.
"""
import argparse
import csv
import gzip
import io
import re
import sys
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

BUCKET = "https://storage.googleapis.com/siri_et_files_data-entur-no"
KILDE = "OST"                     # Østfold kollektivtrafikk
OPERATOR = "OST:Operator:254"     # Nobina
UT = Path(__file__).resolve().parent / "data" / "arkiv"
FELT = ["journey_key", "dato", "linje", "retning", "avgang_plan", "avgang_faktisk", "ankomst_plan",
        "ankomst_faktisk", "avgang_forsinkelse", "ankomst_forsinkelse", "maks_forsinkelse",
        "innstilt", "ekstratur", "antall_stopp", "start", "slutt"]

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

    a_plan, a_fakt = tid(f["aimedDepartureTime"]), tid(f["departureTime"])
    k_plan, k_fakt = tid(s["aimedArrivalTime"]), tid(s["arrivalTime"])
    maks = None
    if not innstilt:
        for r in rader:
            if r["stopCancellation"] == "true":
                continue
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
        "slutt": lokal(k_fakt if k_fakt and not innstilt else k_plan),
    }


def behandle(dato):
    filer = filer_for(dato)
    if not filer:
        return None
    turer = {}
    for key in filer:
        data = gzip.decompress(hent(f"{BUCKET}/{key}"))
        for r in csv.DictReader(io.StringIO(data.decode("utf-8"))):
            if r.get("operatorRef") == OPERATOR and r.get("serviceJourneyId"):
                turer.setdefault(r["serviceJourneyId"], []).append(r)
    ut = sorted((oppsummer(v) for v in turer.values()),
                key=lambda x: (int(x["linje"]) if x["linje"].isdigit() else 999, x["avgang_plan"]))
    UT.mkdir(parents=True, exist_ok=True)
    with (UT / f"{dato}.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FELT)
        w.writeheader()
        w.writerows(ut)
    return len(ut)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--dager", type=int, default=62)
    a = p.parse_args()
    i_dag = date.today()
    for n in range(1, a.dager + 1):
        dato = (i_dag - timedelta(days=n)).isoformat()
        if (UT / f"{dato}.csv").exists():
            continue
        try:
            antall = behandle(dato)
            print(f"{dato}: {antall} turer" if antall is not None else f"{dato}: ikke publisert ennå")
        except Exception as e:
            print(f"{dato}: feil: {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
