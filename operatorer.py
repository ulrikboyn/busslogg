"""Selskapene (operatørene) i Østfold: navn, transportmiddel og hvordan kjøretøyene nummereres.

Brukes av loggeren, avvik, arkivet og bygg.py. Nettsiden får samme oversikt i web/operatorer.json.

Kjøretøy-ID-ene fra Entur ser forskjellige ut per selskap:
  Nobina         OST:Vehicle:254_NO1587      -> 1587 (vognnummeret på bussen, som før)
  Andre i ØKT    3390103352 o.l.             -> boreal-3390103352 (selskapets egen ID)
  Vy tog         139-2026-12-13              -> vytog-139 (tognummeret; togsettet er ikke offentlig)
  Ferjer         257845600 (MMSI)            -> basto-Bastø VI, norled-Torine (fergens navn når MMSI er kjent)
  Vy Express     VYX:VehicleRef:4742396      -> vyekspress-4742396 (ny ID for hver tur, se TUR_ID)
Alle andre enn Nobina får selskapsnøkkelen foran nummeret, så like nummer hos to selskaper ikke blandes.
Vy Buss sender to slags ID: «152_x0020_1337» (Moss, _x0020_ er et kodet mellomrom -> vognnummer 1337)
og 10-sifrede ID-er som 3620502529, i likhet med Boreal (3390103352). De 10-sifrede er stabile, men ikke
offentlige vognnumre (ingen kjent kobling); nettsiden viser de fire siste sifrene («…2529»).
I helgene sender Vy Buss og Boreal ofte ingen posisjoner, bare sanntidstider.
Linjer utenfor ØKT får kodeområdet foran linjenummeret (VYG-R20, BFO-1000, FLI-600), fordi f.eks.
FlixBus og Vy Bus4You har linje 600 og 300 akkurat som ØKT.
"""
import json
import re
from pathlib import Path

# nøkkel: (navn, transportmiddel, farge på nettsiden)
SELSKAP = {
    "nobina":      ("Nobina", "buss", "#c62a2f"),
    "vybuss":      ("Vy Buss", "buss", "#0f7a5a"),
    "boreal":      ("Boreal", "buss", "#2a5d9f"),
    "minibuss":    ("Minibuss 24/7", "buss", "#7a6a55"),
    "vybussab":    ("Vy Buss AB", "buss", "#3f8f7a"),
    "vyekspress":  ("Vy Express", "ekspressbuss", "#2f6f5e"),
    "bus4you":     ("Vy Bus4You", "ekspressbuss", "#5a7f3a"),
    "flybussen":   ("Flybussen", "ekspressbuss", "#8a5a9e"),
    "flixbus":     ("FlixBus", "ekspressbuss", "#6c9a1f"),
    "vytog":       ("Vy tog", "tog", "#1f4d3f"),
    "sj":          ("SJ", "tog", "#3a3f46"),
    "goahead":     ("Go-Ahead", "tog", "#b0452b"),
    "basto":       ("Bastø (Moss–Horten)", "ferje", "#1e4f7a"),
    "norled":      ("Norled", "ferje", "#3b6ea5"),
    "hvalerferga": ("Hvalerferga", "ferje", "#4f8bb0"),
    "byferga":     ("Byferga", "ferje", "#5d7f99"),
}
TRANSPORTMIDDEL = {"buss": "Buss", "ekspressbuss": "Ekspressbuss", "tog": "Tog", "ferje": "Ferje"}

# operatorRef i ØKT (kodeområde OST) -> nøkkel
OST_OPERATOR = {
    "OST:Operator:254": "nobina",
    "OST:Operator:152": "vybuss",
    "OST:Operator:923": "boreal",
    "OST:Operator:156": "minibuss",
    "OST:Operator:953": "vybussab",
    "OST:Operator:153": "hvalerferga",
    "OST:Operator:155": "byferga",
    "OST:Operator:255": "norled",
}
NOBINA_REF = "OST:Operator:254"

# ØKT-linjene per selskap (Enturs reiseplanlegger, desember 2026). Brukes når Entur ikke oppgir selskap,
# f.eks. i arkivet. Linjer som ikke står her, slås opp i data/meta/linjer.json (lært av loggeren).
_OST_LINJER = {
    "nobina": "600 2 5 4 7 8 1 12 10 13 14 152 153 154 155 150 151 156 157 158 159 142 143 130 131 132 133 138 "
              "134 135 136 137 120 123 197 199 192 194 195 185 186 187 188 181 183 184 189 190 191 171 172 178 "
              "179 180 163 164 165 160 161 162 110 116 117 112 113 114 115 101 102 103",
    "vybuss": "620 413 414 415 416 410 411 412 417 418 402 403 404 405 400 401 406 407 408 409 471 472 473 470 475 "
              "476 477 460 461 462 463 468 469 464 465 466 467 450 451 452 457 458 459 453 454 455 456 9 40 41 42 "
              "22 23 20 21 24 251 252 253 254 250 255 256 257 204 205 206 207 200 201 640 641",
    "boreal": "633 634 630 631 632 474 33 34 32 35 310 303 304 305 306 300 301 302 307 308 309 350 351 352 353 354 355",
    "minibuss": "799", "norled": "801", "byferga": "803 804 805", "vybussab": "111",
}
OST_LINJE = {l: k for k, v in _OST_LINJER.items() for l in v.split()}
# Selskaper med faste ruter i Østfold. De vises alltid i selskapsvalget, også før de har data.
# Andre selskaper (FlixBus, SJ, Flybussen …) vises når de er sett.
FASTE = ("nobina", "vybuss", "boreal", "minibuss", "vybussab", "norled", "byferga", "hvalerferga",
         "basto", "vytog", "vyekspress")

# Andre kodeområder som kjører i Østfold -> nøkkel. Ruter (RUT) og andre fylker tas ikke med,
# selv om de er innenfor rektangelet rundt Østfold.
KODEOMRADE = {
    "VYG": "vytog", "SJV": "sj", "GOA": "goahead", "BFO": "basto",
    "VYX": "vyekspress", "VYB": "bus4you", "NBU": "flybussen", "FLI": "flixbus",
}

# Rektangel rundt Østfold (Hvaler/Halden i sør, Indre Østfold i nord, Moss–Horten-fergen i vest)
BOKS = {"minLat": 58.95, "minLon": 10.45, "maxLat": 59.72, "maxLon": 11.95}

# Fergenes MMSI-nummer -> navn (fergene sender MMSI som kjøretøy-ID). Kilde: VesselFinder/MarineTraffic.
MMSI = {
    "259029500": "Torine",          # Norled, Hvaler (linje 801)
    "258006540": "Hvaler",
    "259401000": "Bastø I",
    "259402000": "Bastø II",
    "257845600": "Bastø IV",
    "257846800": "Bastø V",
    "257847600": "Bastø VI",
    "257122880": "Bastø Electric",
}

# Selskaper der Entur oppgir en ny kjøretøy-ID for hver tur (Vy Express, Bus4You, FlixBus: ingen ID
# går igjen på to turer). Tallene er ikke vognnumre, så de vises ikke og telles ikke som kjøretøy.
TUR_ID = ("vyekspress", "bus4you", "flixbus")


def har_vognnr(selskap):
    """Om kjøretøynummeret er et ekte kjøretøy som kan følges fra tur til tur (ikke tog eller tur-ID)."""
    return selskap not in TUR_ID and SELSKAP.get(selskap, ("", ""))[1] != "tog"


# Selskapene busslogg logger og viser. Fra 17.12.2026 bare Nobina: de andre er fjernet, og rens.py
# sletter dataene deres ved hver lagring. Resten av koden for flere selskaper ligger igjen.
TATT_MED = ("nobina",)


ROT = Path(__file__).resolve().parent
META = ROT / "data" / "meta" / "linjer.json"     # linje -> {navn, operator, modus, ref}, lært av loggeren


def fra_ref(operator_ref="", kodeomrade="", linje=""):
    """Finner selskapsnøkkelen. Mangler operatorRef (skjer i ØKT-data), brukes linja."""
    if operator_ref in OST_OPERATOR:
        return OST_OPERATOR[operator_ref]
    if kodeomrade and kodeomrade != "OST":
        return KODEOMRADE.get(kodeomrade, kodeomrade.lower())
    if operator_ref:
        cs = operator_ref.split(":", 1)[0]
        if cs != "OST" and cs in KODEOMRADE:
            return KODEOMRADE[cs]
    if linje:
        m = linje_meta().get(linje)
        if m and m.get("operator"):
            return m["operator"]
        if linje in OST_LINJE:
            return OST_LINJE[linje]
    return "ukjent"


def linjekode(public_code, kodeomrade="OST"):
    """Linjenøkkelen vi lagrer: ØKT-linjer som før ('7'), andre med kodeområdet foran ('VYG-R20')."""
    pc = (public_code or "").strip()
    if not pc or kodeomrade in ("", "OST"):
        return pc
    return f"{kodeomrade}-{pc}"


def vis_linje(linje):
    return re.sub(r"^[A-Z]{3}-", "", linje or "")


_NOBINA = re.compile(r"(^|:)254_")


def kjoretoy_nr(vehicle_id, selskap):
    """Kjøretøy-ID fra Entur -> nummeret vi lagrer (se modulteksten)."""
    vid = vehicle_id or ""
    if selskap == "nobina":
        m = re.search(r"_NO(\d+)$", vid) or re.search(r"_x0020_(\d+)$", vid)
        if m:
            return m.group(1)
        rest = _NOBINA.split(vid)[-1] if _NOBINA.search(vid) else vid.split(":")[-1]
        return re.sub(r"[^A-Za-z0-9-]", "", rest) or vid
    rest = vid.split(":")[-1]
    if selskap in ("vytog", "sj", "goahead"):
        rest = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", rest)           # tognummer uten dato
    elif SELSKAP.get(selskap, ("", ""))[1] == "ferje":
        rest = MMSI.get(rest, rest)
    rest = rest.replace("_x0020_", "_")                       # 152_x0020_1337 = «152 1337»
    rest = re.sub(r"^\d+_", "", rest) if selskap in OST_OPERATOR.values() else rest   # 152_1234 -> 1234
    rest = re.sub(r"[^0-9A-Za-zÆØÅæøå .-]", "", rest).strip() or vid
    return f"{selskap}-{rest}"


def normaliser_nr(nr):
    """Eldre lagrede nummer -> dagens form (ferjer lagret med MMSI før navnet var kjent,
    Vy Buss lagret som vybuss-x00201337 før _x0020_ ble tolket som mellomrom)."""
    m = re.match(r"^([a-z0-9]+)-x0020(\d+)$", nr or "")
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    m = re.match(r"^([a-z0-9]+)-(\d{9})$", nr or "")
    if m and m.group(2) in MMSI and SELSKAP.get(m.group(1), ("", ""))[1] == "ferje":
        return f"{m.group(1)}-{MMSI[m.group(2)]}"
    return nr


def selskap_for_nr(nr):
    """Hvilket selskap et lagret kjøretøynummer tilhører (nummer uten prefiks er Nobina)."""
    m = re.match(r"^([a-z0-9]+)-", nr or "")
    return m.group(1) if m and m.group(1) in SELSKAP else "nobina"


def vis_nr(nr):
    if selskap_for_nr(nr) == "nobina":
        return nr or ""
    rest = re.sub(r"^[a-z0-9]+-", "", nr or "")
    return "…" + rest[-4:] if re.fullmatch(r"\d{10}", rest) else rest   # lange ID-er: de fire siste sifrene


_meta = None


def linje_meta():
    global _meta
    if _meta is None:
        try:
            _meta = json.loads(META.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _meta = {}
    return _meta


def husk_linje(linje, navn, selskap, modus, ref=""):
    """Loggeren lærer linjenavn og selskap fra kjøretøyene. Returnerer True hvis noe er nytt."""
    m = linje_meta()
    ny = {"navn": navn or "", "operator": selskap, "modus": modus or "", "ref": ref or ""}
    gammel = m.get(linje)
    if gammel and all(gammel.get(k) == v for k, v in ny.items() if v):
        return False
    m[linje] = {**(gammel or {}), **{k: v for k, v in ny.items() if v}}
    return True


def lagre_linjer():
    if _meta is None:
        return
    META.parent.mkdir(parents=True, exist_ok=True)
    tekst = json.dumps(_meta, ensure_ascii=False, sort_keys=True, indent=0)
    if not META.exists() or META.read_text(encoding="utf-8") != tekst:
        META.write_text(tekst, encoding="utf-8")


def modus_tekst(m):
    """Entur-transportmiddel -> vårt ord."""
    m = (m or "").lower()
    return {"bus": "buss", "coach": "ekspressbuss", "rail": "tog", "ferry": "ferje", "water": "ferje",
            "tram": "trikk", "metro": "t-bane"}.get(m, m)


def til_nettsiden():
    """Det nettsiden trenger: selskapene og hvilket selskap hver linje tilhører."""
    linjer = {l: {"o": v.get("operator", ""), "n": v.get("navn", ""), "m": v.get("modus", "")}
              for l, v in linje_meta().items()}
    rute = {}
    for k in OST_LINJE.values():
        rute[k] = rute.get(k, 0) + 1
    for k in FASTE:
        rute.setdefault(k, 0)
    return {"selskap": {k: {"navn": n, "modus": m, "farge": f, **({"rute": rute[k]} if k in rute else {}),
                            **({} if har_vognnr(k) else {"vognnr": False})}
                        for k, (n, m, f) in SELSKAP.items()},
            "transportmiddel": TRANSPORTMIDDEL, "linjer": linjer}
