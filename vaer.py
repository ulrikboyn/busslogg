#!/usr/bin/env python3
"""
Henter været time for time for Nedre Glomma fra Open-Meteo (modelldata fra bl.a. MET Norway,
CC BY 4.0) og lagrer det i data/vaer/ÅÅÅÅ-MM.csv. Første gang hentes de siste 92 dagene, deretter
bare de siste par døgnene, og bare når siste lagrede time er over en time gammel.
Kun Python standardbibliotek.
"""
import csv
import json
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data" / "vaer"
# Midt mellom Fredrikstad og Sarpsborg (Rolvsøy)
LAT, LON = 59.25, 11.02
VARIABLER = ["temperature_2m", "precipitation", "rain", "snowfall", "snow_depth", "wind_speed_10m", "weather_code"]
FELT = ["tid", "temp", "nedbor", "regn", "sno", "snodybde", "vind", "kode"]


def _les_alle():
    rader = {}
    for p in sorted(DATA.glob("????-??.csv")):
        with p.open(encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                rader[r["tid"]] = r
    return rader


def siste_time():
    filer = sorted(DATA.glob("????-??.csv"))
    if not filer:
        return None
    siste = None
    with filer[-1].open(encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            siste = r["tid"]
    return siste


def hent(tving=False):
    """Returnerer antall nye/oppdaterte timer, eller 0 om det ikke var nødvendig å hente."""
    na = datetime.now()
    siste = siste_time()
    if not tving and siste and datetime.fromisoformat(siste) >= na.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1):
        return 0
    dager_bak = 92 if not siste else min(92, max(2, (na - datetime.fromisoformat(siste)).days + 2))
    url = ("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s&hourly=%s&past_days=%d"
           "&forecast_days=1&timezone=Europe%%2FOslo&wind_speed_unit=ms" % (LAT, LON, ",".join(VARIABLER), dager_bak))
    req = urllib.request.Request(url, headers={"User-Agent": "busslogg (github.com/ulrikboyn/busslogg)"})
    with urllib.request.urlopen(req, timeout=30) as r:
        h = json.loads(r.read())["hourly"]
    grense = na.strftime("%Y-%m-%dT%H:00")
    rader = _les_alle()
    endret = 0
    for i, t in enumerate(h["time"]):
        if t > grense:                     # bare timer som har vært
            break
        ny = {"tid": t}
        for f, v in zip(FELT[1:], VARIABLER):
            x = h.get(v, [None] * len(h["time"]))[i]
            ny[f] = "" if x is None else (int(x) if v == "weather_code" else round(x, 2))
        ny = {k: str(v) for k, v in ny.items()}
        if rader.get(t) != ny:
            rader[t] = ny
            endret += 1
    if endret:
        DATA.mkdir(parents=True, exist_ok=True)
        per_mnd = {}
        for t, r in rader.items():
            per_mnd.setdefault(t[:7], []).append(r)
        for mnd, liste in per_mnd.items():
            with (DATA / f"{mnd}.csv").open("w", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=FELT)
                w.writeheader()
                w.writerows(sorted(liste, key=lambda r: r["tid"]))
    return endret


if __name__ == "__main__":
    print(f"vaer: {hent(tving=True)} timer oppdatert")
