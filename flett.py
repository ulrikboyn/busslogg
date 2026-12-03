#!/usr/bin/env python3
"""Fletter dagsfiler fra to kilder rad for rad, så to logger-kjøringer aldri kan
overskrive hverandre.  Bruk:  python3 flett.py <mappe med våre filer> <data-mappen> [nøkkelfelt,…]
Radene er nøklet på (journey_key, buss_nr) som standard; avviksfilene bruker bare journey_key.
Ved overlapp vinner den nyeste raden (seneste sist_sett), men vi beholder tidligste
første observasjon, seneste siste observasjon (med tilhørende forsinkelse),
største maksforsinkelse og flest observasjoner."""
import csv, sys
from pathlib import Path

def les(f, nokkel=("journey_key", "buss_nr")):
    if not f.exists():
        return [], {}
    with f.open(encoding="utf-8") as fh:
        r = csv.DictReader(fh)
        return list(r.fieldnames or []), {tuple(x.get(k, "") for k in nokkel): x for x in r}

def tall(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None

def flett_rad(a, b):
    nyere = (b.get("sist_sett") or "") > (a.get("sist_sett") or "")
    forste = min(x for x in (a.get("forste_sett") or "9", b.get("forste_sett") or "9"))
    for k, v in b.items():
        if v not in (None, "") and (nyere or not a.get(k)):
            a[k] = v
    if forste != "9":
        a["forste_sett"] = forste
    m = [x for x in (tall(a.get("maks_forsinkelse")), tall(b.get("maks_forsinkelse"))) if x is not None]
    if m:
        a["maks_forsinkelse"] = str(max(m))
    o = [x for x in (tall(a.get("ant_obs")), tall(b.get("ant_obs"))) if x is not None]
    if o:
        a["ant_obs"] = str(max(o))
    return a

def main(vare, data, nokkel=("journey_key", "buss_nr")):
    vare, data = Path(vare), Path(data)
    data.mkdir(parents=True, exist_ok=True)
    for f in sorted(vare.glob("*.csv")):
        mal = data / f.name
        felt_a, a = les(mal, nokkel)
        felt_b, b = les(f, nokkel)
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
    main(sys.argv[1], sys.argv[2], tuple(sys.argv[3].split(",")) if len(sys.argv) > 3 else ("journey_key", "buss_nr"))
