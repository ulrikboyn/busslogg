#!/usr/bin/env python3
"""
Push-varsler via ntfy (https://ntfy.sh) – gratis, uten konto.

Brukeren abonnerer i ntfy-appen på emnene for linjene og bussene sine:
  <PREFIKS>-alle        alle innstilte Nobina-turer + ukesrapport hver mandag
  <PREFIKS>-l<linje>    innstilte turer og forsinkelser over 15 min på linjen
  <PREFIKS>-b<nr>       når bussen kommer ut i trafikk for første gang i dag
Hvert varsel sendes bare én gang (husket i data/varsler/ÅÅÅÅ-MM-DD.json).
"""
import json
import urllib.request
from datetime import datetime
from pathlib import Path

PREFIKS = "busslogg-ub7q3"
SIDE = "https://ulrikboyn.github.io/busslogg/"
GRENSE_FORSINKELSE = 15 * 60      # sekunder
MAKS_PER_DAG = 600                # sikkerhetsgrense mot ntfy-kvoten

MAPPE = Path(__file__).resolve().parent / "data" / "varsler"
_tilstand = {}                    # dato -> {"sendt": set(), "antall": int}
_endret = set()


def _dag(dato):
    if dato not in _tilstand:
        t = {"sendt": set(), "antall": 0}
        f = MAPPE / f"{dato}.json"
        if f.exists():
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                t = {"sendt": set(d.get("sendt", [])), "antall": int(d.get("antall", 0))}
            except (OSError, ValueError):
                pass
        _tilstand[dato] = t
    return _tilstand[dato]


def _send(emner, tittel, tekst, lenke="", tagger=""):
    for emne in emner:
        melding = {"topic": f"{PREFIKS}-{emne}", "title": tittel, "message": tekst}
        if lenke:
            melding["click"] = lenke
        if tagger:
            melding["tags"] = [t for t in tagger.split(",") if t]
        req = urllib.request.Request("https://ntfy.sh/", data=json.dumps(melding).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            urllib.request.urlopen(req, timeout=10).read()
        except Exception as e:
            print("  ntfy feilet:", emne, e)


def varsle(nokkel, emner, tittel, tekst, lenke="", tagger="", dato=None):
    """Sender varselet hvis det ikke er sendt før i dag. Returnerer True hvis sendt."""
    dato = dato or datetime.now().strftime("%Y-%m-%d")
    t = _dag(dato)
    if nokkel in t["sendt"] or t["antall"] >= MAKS_PER_DAG:
        return False
    t["sendt"].add(nokkel)
    t["antall"] += 1
    _endret.add(dato)
    _send(emner, tittel, tekst, lenke, tagger)
    return True


def er_sendt(nokkel, dato=None):
    return nokkel in _dag(dato or datetime.now().strftime("%Y-%m-%d"))["sendt"]


def merk_sendt(nokkel, dato=None):
    """Husk en hendelse uten å varsle (f.eks. ting som allerede er passert)."""
    dato = dato or datetime.now().strftime("%Y-%m-%d")
    t = _dag(dato)
    if nokkel not in t["sendt"]:
        t["sendt"].add(nokkel)
        _endret.add(dato)


# ---------- hendelser ----------

def buss_ute(nr, linje, avgang, til, dato):
    varsle(f"b|{nr}", [f"b{nr}"], f"Buss {nr} er ute",
           f"Buss {nr} kjører linje {linje}" + (f" (avgang {avgang})" if avgang else "") + (f" mot {til}" if til else "") + ".",
           f"{SIDE}#buss-{nr}", "bus", dato)


def forsinket(nokkel, nr, linje, avgang, fra, til, sek, dato):
    if sek < GRENSE_FORSINKELSE:
        return
    m = round(sek / 60)
    varsle(f"f|{nokkel}", [f"l{linje}"], f"Linje {linje}: {m} min forsinket",
           f"Avgang {avgang or '?'}" + (f" fra {fra}" if fra else "") + (f" mot {til}" if til else "") + f" er {m} min forsinket (buss {nr}).",
           f"{SIDE}#linje-{linje}", "hourglass", dato)


def innstilt(nokkel, linje, avgang, fra, til, dato, typ="innstilt", n=None, tot=None):
    """Varsler bare om turer som ikke har gått ennå (avgang fra 5 min siden og fremover)."""
    na = datetime.now()
    try:
        t = datetime.fromisoformat(f"{dato}T{avgang}:00")
    except ValueError:
        t = None
    if t is not None and (t - na).total_seconds() < -300:
        merk_sendt(f"i|{nokkel}", dato)
        return
    hva = ("er innstilt" if typ == "innstilt" else
           f"er delvis innstilt ({n} av {tot} stopp utgår)" if n is not None and tot else "er delvis innstilt")
    varsle(f"i|{nokkel}", [f"l{linje}", "alle"], f"Linje {linje}: tur {avgang} {hva.split(' (')[0]}",
           f"Turen kl. {avgang}" + (f" fra {fra}" if fra else "") + (f" mot {til}" if til else "") + f" {hva}.",
           f"{SIDE}#linje-{linje}", "warning", dato)


def ukesrapport(uke):
    """uke: ett element fra web/uke.json. Sendes én gang, mandag morgen."""
    if not uke or not uke.get("turer"):
        return
    linjer = sorted([l for l in uke.get("linjer", []) if l[1] >= 30], key=lambda l: -(l[3] or 0))[:3]
    deler = [f"{uke['turer']} turer, snitt {uke['snitt_min']:+.1f} min ved endestopp, {uke['andel_sent']} % over 3 min.",
             f"{uke['innstilt']} innstilte turer."]
    if linjer:
        deler.append("Mest forsinket: " + ", ".join(f"linje {l[0]} ({l[3]:+.1f} min)" for l in linjer) + ".")
    if uke.get("typer"):
        deler.append("Per type: " + ", ".join(f"{t[1]} {t[3]:+.1f} min" for t in uke["typer"] if t[3] is not None) + ".")
    varsle(f"uke|{uke['uke']}", ["alle"], f"Ukesrapport {uke['uke'].replace('-W', ' uke ')}", " ".join(deler),
           f"{SIDE}#uke", "bar_chart")


def lagre():
    MAPPE.mkdir(parents=True, exist_ok=True)
    for dato in sorted(_endret):
        t = _tilstand[dato]
        (MAPPE / f"{dato}.json").write_text(json.dumps({"antall": t["antall"], "sendt": sorted(t["sendt"])},
                                                       ensure_ascii=False), encoding="utf-8")
    _endret.clear()
