"""Sletter data om andre selskaper enn Nobina (operatorer.TATT_MED).

Busslogg logget alle selskaper i Østfold 13.–17. desember 2026. Etter det skal bare Nobina være med,
og dataene om de andre er slettet. lagre.sh kjører dette skriptet ved hver lagring (etter fletting,
før bygg.py), så rader fra en kjøring som fortsatt brukte gammel kode aldri blir liggende igjen.

  data/ÅÅÅÅ-MM-DD.csv, data/avvik/, data/arkiv/   rader med operator-kolonne: bare Nobina beholdes
  data/strekning/, data/okt/, data/ekstra/        bare Nobinas linjer beholdes
  data/meta/linjer.json                           bare Nobinas linjer beholdes
"""
import csv
import io
import json
from pathlib import Path

import operatorer

ROT = Path(__file__).resolve().parent
DATA = ROT / "data"
MED = set(operatorer.TATT_MED)


def nobina_linjer():
    """Linjene Nobina kjører: kjent fra rutetabellen + linjer der Nobina-busser er logget (f.eks. 633)."""
    linjer = {l for l, sk in operatorer.OST_LINJE.items() if sk in MED}
    try:
        meta = json.loads((DATA / "meta" / "linjer.json").read_text(encoding="utf-8"))
        linjer |= {l for l, v in meta.items() if v.get("operator") in MED}
    except (OSError, ValueError):
        pass
    return linjer


def rens_csv(sti, behold):
    tekst = sti.read_text(encoding="utf-8")
    nl = "\r\n" if "\r\n" in tekst else "\n"
    rader = list(csv.reader(io.StringIO(tekst, newline="")))
    if not rader:
        return 0
    hode, resten = rader[0], rader[1:]
    ny = [r for r in resten if not r or behold(dict(zip(hode, r)))]
    if len(ny) == len(resten):
        return 0
    buf = io.StringIO()
    csv.writer(buf, lineterminator=nl).writerows([hode] + ny)
    sti.write_text(buf.getvalue(), encoding="utf-8")
    return len(resten) - len(ny)


def main():
    linjer = nobina_linjer()
    per_operator = lambda r: (r.get("operator") or "nobina") in MED if "operator" in r else r.get("linje") in linjer
    per_linje = lambda r: r.get("linje") in linjer if "linje" in r else True
    slettet = 0
    for sti in sorted(DATA.glob("20*.csv")):
        slettet += rens_csv(sti, per_operator)
    for mappe in ("avvik", "arkiv"):
        for sti in sorted((DATA / mappe).glob("*.csv")):
            slettet += rens_csv(sti, per_operator)
    for mappe in ("strekning", "okt", "ekstra"):
        for sti in sorted((DATA / mappe).glob("*.csv")):
            slettet += rens_csv(sti, per_linje)
    meta_sti = DATA / "meta" / "linjer.json"
    try:
        meta = json.loads(meta_sti.read_text(encoding="utf-8"))
        ny = {l: v for l, v in meta.items() if v.get("operator", "nobina") in MED}
        if len(ny) != len(meta):
            slettet += len(meta) - len(ny)
            meta_sti.write_text(json.dumps(ny, ensure_ascii=False, sort_keys=True, indent=0), encoding="utf-8")
    except (OSError, ValueError):
        pass
    print(f"rens.py: {slettet} rader om andre selskaper slettet" if slettet else "rens.py: ingenting å slette")


if __name__ == "__main__":
    main()
