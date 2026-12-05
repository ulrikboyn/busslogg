#!/usr/bin/env python3
"""
Lagrer Østfold kollektivtrafikks trafikkmeldinger om innstilte turer (RSS) i data/okt/ÅÅÅÅ-MM-DD.csv.

RSS-strømmen inneholder bare de 30 nyeste meldingene. På dager med mange innstillinger faller de eldste
ut i løpet av få timer, så de må lagres fortløpende. Loggeren kaller hent() hvert 2. minutt.
Mange av disse innstillingene finnes ikke i Enturs SIRI-ET, så denne kilden utfyller avvik.py.
Kun Python standardbibliotek.
"""
import csv
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path

URL = "https://www.ostfold-kollektiv.no/rss/avvik"
DATA = Path(__file__).resolve().parent / "data" / "okt"
FELT = ["id", "dato", "linje", "avgang", "fra", "type", "publisert", "tittel", "tekst"]

_dager = {}      # dato -> {id: rad}
_endret = set()


def _les(dato):
    if dato not in _dager:
        p = DATA / f"{dato}.csv"
        rader = {}
        if p.exists():
            with p.open(encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    rader[r["id"]] = r
        _dager[dato] = rader
    return _dager[dato]


def tolk(xml_tekst):
    """Gjør RSS om til rader. Bare meldinger om innstilte (eller delvis innstilte) enkeltturer tas med."""
    ut = []
    rot = ET.fromstring(xml_tekst)
    for it in rot.iter("item"):
        g = lambda n: (it.findtext(n) or "").strip()
        tittel, tekst = g("title"), g("description")
        m = re.match(r"^Linje\s+([^\s:]+)\s*:", tittel, re.I)
        k = re.search(r"fra (.+?) kl\.?\s*(\d{1,2})[:.](\d{2})", tekst, re.I)
        if not m or not k or not re.search(r"innstilt", tittel + " " + tekst, re.I):
            continue
        try:
            pub = parsedate_to_datetime(g("pubDate")).astimezone()
        except (TypeError, ValueError):
            continue
        avg = f"{int(k.group(2)):02d}:{k.group(3)}"
        dato = pub.date()
        # meldt i går kveld for en tur tidlig i dag
        if avg < (pub - timedelta(minutes=60)).strftime("%H:%M") and pub.hour >= 12:
            dato += timedelta(days=1)
        ut.append({
            "id": g("guid") or f"{m.group(1)}|{avg}|{pub:%Y-%m-%dT%H:%M}",
            "dato": dato.isoformat(), "linje": m.group(1), "avgang": avg, "fra": k.group(1).strip(),
            "type": "delvis" if re.search(r"delvis", tittel + tekst, re.I) else "innstilt",
            "publisert": pub.strftime("%Y-%m-%dT%H:%M"), "tittel": tittel, "tekst": tekst,
        })
    return ut


def hent():
    """Henter strømmen og lagrer nye meldinger. Returnerer antall nye."""
    req = urllib.request.Request(URL, headers={"User-Agent": "busslogg (github.com/ulrikboyn/busslogg)"})
    with urllib.request.urlopen(req, timeout=30) as r:
        tekst = r.read().decode("utf-8", "replace")
    nye = 0
    for rad in tolk(tekst):
        dag = _les(rad["dato"])
        if rad["id"] not in dag:
            dag[rad["id"]] = rad
            _endret.add(rad["dato"])
            nye += 1
    return nye


def lagre():
    if not _endret:
        return
    DATA.mkdir(parents=True, exist_ok=True)
    for dato in sorted(_endret):
        with (DATA / f"{dato}.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=FELT)
            w.writeheader()
            w.writerows(sorted(_dager[dato].values(), key=lambda r: (r["avgang"], r["linje"])))
    _endret.clear()


if __name__ == "__main__":
    print(f"okt: {hent()} nye meldinger")
    lagre()
