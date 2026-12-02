#!/usr/bin/env python3
"""Fletter dagsfiler fra to kilder rad for rad, så to logger-kjøringer aldri kan
overskrive hverandre.  Bruk:  python3 flett.py <mappe med våre filer> <data-mappen>
Radene er nøklet på (journey_key, buss_nr). Ved overlapp beholdes tidligste
første observasjon, seneste siste observasjon (med tilhørende forsinkelse),
største maksforsinkelse og flest observasjoner."""
import csv, sys
from pathlib import Path

def les(f):
    if not f.exists():
        return [], {}
    with f.open(encoding="utf-8") as fh:
        r = csv.DictReader(fh)
        return list(r.fieldnames or []), {(x["journey_key"], x["buss_nr"]): x for x in r}

def tall(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None

def flett_rad(a, b):
    for k, v in b.items():
        if v and not a.get(k):
            a[k] = v
    if b.get("forste_sett") and b["forste_sett"] < (a.get("forste_sett") or "9"):
        a["forste_sett"] = b["forste_sett"]
    if (b.get("sist_sett") or "") > (a.get("sist_sett") or ""):
        a["sist_sett"] = b["sist_sett"]
        if b.get("siste_forsinkelse") not in (None, ""):
            a["siste_forsinkelse"] = b["siste_forsinkelse"]
    m = [x for x in (tall(a.get("maks_forsinkelse")), tall(b.get("maks_forsinkelse"))) if x is not None]
    if m:
        a["maks_forsinkelse"] = str(max(m))
    o = [x for x in (tall(a.get("ant_obs")), tall(b.get("ant_obs"))) if x is not None]
    if o:
        a["ant_obs"] = str(max(o))
    return a

def main(vare, data):
    vare, data = Path(vare), Path(data)
    for f in sorted(vare.glob("*.csv")):
        mal = data / f.name
        felt_a, a = les(mal)
        felt_b, b = les(f)
        felt = list(felt_a) + [x for x in felt_b if x not in felt_a]   # nye kolonner (f.eks. ankomst) beholdes
        for k, r in b.items():
            a[k] = flett_rad(a[k], r) if k in a else r
        rader = sorted(a.values(), key=lambda r: (
            int(r["linje"]) if str(r.get("linje", "")).isdigit() else 999, r.get("forste_sett", "")))
        tmp = mal.with_suffix(".csv.tmp")
        with tmp.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=felt, extrasaction="ignore")
            w.writeheader()
            w.writerows(rader)
        tmp.replace(mal)
        print(f"Flettet {f.name}: {len(b)} egne rader, {len(rader)} totalt")

if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
