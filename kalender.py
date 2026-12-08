"""Dagtyper for bussene: vanlig hverdag, skoleferie, lørdag og søndag/helligdag.

Bussene kjører etter rutetype, ikke bare etter ukedag: helligdager kjøres med søndagsruter, julaften og
nyttårsaften med lørdagsruter, og hverdager i skoleferien uten skoleturer (og dermed med andre omløp).
Skoleferiene og spesialdagene står i oppsett.py. Brukes av bygg.py, og nettsiden får de samme dagtypene
gjennom web/kalender.json.
"""
from datetime import date, timedelta
from functools import lru_cache

from oppsett import SKOLEFERIER, SPESIALDAGER

DAGTYPER = ("hverdag", "ferie", "lordag", "sondag")


def paskedag(aar):
    """1. påskedag i den gregorianske kalenderen (Meeus/Jones/Butcher)."""
    a = aar % 19
    b, c = divmod(aar, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    mnd, dag = divmod(h + l - 7 * m + 114, 31)
    return date(aar, mnd, dag + 1)


@lru_cache(maxsize=None)
def helligdager(aar):
    """Offentlige høytidsdager i Norge: {dato: navn}. Faller to på samme dag, slås navnene sammen."""
    p = paskedag(aar)
    ut = {}
    for d, navn in ((date(aar, 1, 1), "1. nyttårsdag"), (p - timedelta(3), "Skjærtorsdag"),
                    (p - timedelta(2), "Langfredag"), (p, "1. påskedag"), (p + timedelta(1), "2. påskedag"),
                    (date(aar, 5, 1), "1. mai"), (date(aar, 5, 17), "17. mai"),
                    (p + timedelta(39), "Kristi himmelfartsdag"), (p + timedelta(49), "1. pinsedag"),
                    (p + timedelta(50), "2. pinsedag"), (date(aar, 12, 25), "1. juledag"),
                    (date(aar, 12, 26), "2. juledag")):
        ut[d] = f"{ut[d]} og {navn}" if d in ut else navn
    return ut


@lru_cache(maxsize=None)
def dagtype(dato):
    """'ÅÅÅÅ-MM-DD' -> (dagtype, navn på dagen). Navnet er tomt for vanlige dager."""
    d = date.fromisoformat(dato)
    h = helligdager(d.year).get(d)
    if h:
        return "sondag", h
    if d.weekday() == 6:
        return "sondag", ""
    if dato[5:] in SPESIALDAGER:
        return tuple(SPESIALDAGER[dato[5:]])
    if d.weekday() == 5:
        return "lordag", ""
    for fra, til, navn in SKOLEFERIER:
        if fra <= dato <= til:
            return "ferie", navn
    return "hverdag", ""


def kalender(fra, til):
    """Dagene fra og med fra til og med til som avviker fra vanlig ukedag: {dato: [dagtype, navn]}."""
    ut, d, slutt = {}, date.fromisoformat(fra), date.fromisoformat(til)
    while d <= slutt:
        s = d.isoformat()
        dt, navn = dagtype(s)
        vanlig = "sondag" if d.weekday() == 6 else "lordag" if d.weekday() == 5 else "hverdag"
        if dt != vanlig or navn:
            ut[s] = [dt, navn]
        d += timedelta(1)
    return ut
