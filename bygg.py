#!/usr/bin/env python3
"""
Lager datafilene nettsiden (index.html) bruker, ut fra loggen og Enturs arkiv:

  web/indeks.json          hvilke dager som finnes, linjer, sist oppdatert
  web/punkt.json           punktlighet per dag og linje (alle ØKT-linjer, alle selskaper)
  web/operatorer.json      selskapene (navn, transportmiddel, farge) og hvilket selskap hver linje tilhører
  web/dag/ÅÅÅÅ-MM-DD.json  turer med bussnummer + arkivtider for linjene vi følger
  web/avganger/LINJE.json  historikk og gjetninger per avgang, delt på dagtype (hverdag, skoleferie,
                           lørdag, søndag/helligdag), med hvilke turer bussen vanligvis kjørte rett før
  web/kalender.json        dager med egen dagtype (helligdager, julaften, skoleferier) til nettsiden

Kjøres av GitHub Actions etter hver logging og hver arkivhenting. Kun standardbibliotek.
Skriver bare filer som faktisk har endret seg.
"""
import csv
import json
import shutil
import os
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

ROT = Path(__file__).resolve().parent
DATA, WEB = ROT / "data", ROT / "web"
LINJER = os.environ.get("LINJER", "alle").split(",")   # "alle" = alle Nobina-linjer i dataene
from oppsett import UTELATTE_LINJER                       # linjer med innleide busser uten sporing (f.eks. 197)
from kalender import DAGTYPER, dagtype, kalender            # hverdag / ferie / lordag / sondag (med helligdager)
import operatorer as OP                                      # selskapene, linje- og kjøretøynøkler


def selskap(t):
    """Selskapet for en tur fra loggen (rader fra før selskapskolonnen fantes er Nobina)."""
    return t.get("operator") or OP.selskap_for_nr(t.get("buss_nr"))


def er_tog(sk):
    """Tog (tognummer) og selskaper med ny ID per tur: nummeret er ikke et kjøretøy som kan følges."""
    return not OP.har_vognnr(sk)


def kalt(nr):
    """'1587' -> 'buss 1587', 'basto-Bastø IV' -> 'ferja Bastø IV', 'vytog-139' -> 'tog 139'."""
    m = OP.SELSKAP.get(OP.selskap_for_nr(nr), ("", "buss"))[1]
    return {"ferje": "ferja", "tog": "tog"}.get(m, "buss") + " " + OP.vis_nr(nr)


def busstype(nr):
    sk = OP.selskap_for_nr(nr)
    if sk != "nobina":
        return sk                              # andre selskaper: typen er selskapet
    try:
        n = int(nr)
    except (TypeError, ValueError):
        return "innleid" if nr else "ukjent"   # lånt/innleid buss uten vanlig Nobina-nummer
    # Flåteliste for Nobina Nedre Glomma (busphoto.eu, chassis/VIN): 148 busser levert 2023
    if 1500 <= n <= 1577:
        return "rod-kort"      # BYD K9UD, 12 m (1538–1577)
    if 1578 <= n <= 1601:
        return "rod-lang"      # BYD B15, 15 m
    if 1602 <= n <= 1671:
        return "gronn-kort"    # Scania Interlink LD CNG 4x2, 12,6 m (1602–1620, 1651–1671)
    if 1672 <= n <= 1715:
        return "gronn-lang"    # Scania Interlink LD CNG 6x2*4, 14,9 m
    return "ukjent"


def tall(x):
    try:
        return int(float(x))
    except (TypeError, ValueError):
        return None


def les_csv(sti):
    if not sti.exists():
        return []
    with sti.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def skriv(sti, obj):
    """Skriver JSON bare hvis innholdet er endret. Returnerer True ved endring."""
    tekst = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    if sti.exists() and sti.read_text(encoding="utf-8") == tekst:
        return False
    sti.parent.mkdir(parents=True, exist_ok=True)
    sti.write_text(tekst, encoding="utf-8")
    return True


def les_turer(dato):
    """Slår sammen loggen og eventuelle ekstra turer (f.eks. lagt inn manuelt) for en dag."""
    turer = {}
    for sti in (DATA / f"{dato}.csv", DATA / "ekstra" / f"{dato}.csv"):
        for r in les_csv(sti):
            r["buss_nr"] = OP.normaliser_nr(r["buss_nr"])
            k = (r["journey_key"], r["buss_nr"])
            if k not in turer:
                turer[k] = dict(r)
                continue
            g = turer[k]
            if r["sist_sett"] > g["sist_sett"]:
                g["sist_sett"], g["siste_forsinkelse"] = r["sist_sett"], r["siste_forsinkelse"]
            g["forste_sett"] = min(g["forste_sett"], r["forste_sett"])
            g["maks_forsinkelse"] = max(tall(g["maks_forsinkelse"]) or -99999, tall(r["maks_forsinkelse"]) or -99999)
            for f in ("avgang", "fra", "til"):
                g[f] = g.get(f) or r.get(f)
    return list(turer.values())


def kort(k):
    """'OST:ServiceJourney:7_2603_33|2026-12-02' -> '7_2603_33' (siden legger på resten selv)."""
    return k.split("|")[0].replace("OST:ServiceJourney:", "") if not k.startswith("tidlig|") else k


def tid(iso):
    """Lokal ISO-tid -> 'HH:MM:SS' (dato er gitt av dagen)."""
    return iso[11:19] if iso else ""


def hhmm(iso):
    return iso[11:16] if iso and len(iso) >= 16 else ""


def avgrens_sist(t):
    """Busser kan henge igjen på en gammel tur i sanntidsdataene. Kutt «sist sett» til
    planlagt ankomst + forsinkelse når den ligger urimelig langt etter."""
    sist = t["sist_sett"][:19]
    ank, avg = t.get("ankomst") or "", t.get("avgang") or ""
    if not ank:
        # Ukjent ankomst: en tur som fortsatt «sees» over 2,5 t etter avgang henger fast.
        # Kutt til avgang + 90 min (men aldri før første observasjon + 20 min).
        if not avg:
            return sist
        try:
            a = datetime.fromisoformat(f"{t['forste_sett'][:10]}T{avg}:00")
            if avg < "04:00" and t["forste_sett"][11:16] >= "12:00":
                a += timedelta(days=1)
            if datetime.fromisoformat(sist) > a + timedelta(hours=2.5):
                kutt = max(a + timedelta(minutes=90), datetime.fromisoformat(t["forste_sett"][:19]) + timedelta(minutes=20))
                return min(datetime.fromisoformat(sist), kutt).isoformat()[:19]
        except ValueError:
            pass
        return sist
    try:
        a = datetime.fromisoformat(f"{t['forste_sett'][:10]}T{ank}:00")
        if avg and ank < avg and t["forste_sett"][11:16] >= avg:
            a += timedelta(days=1)
        f = min(max(0, tall(t.get("siste_forsinkelse")) or 0), 45 * 60)
        grense = a + timedelta(seconds=f + 20 * 60)
        if datetime.fromisoformat(sist) > grense:
            return (a + timedelta(seconds=f)).isoformat()[:19]
    except ValueError:
        pass
    return sist


def hent_linjenavn():
    """Henter linjenavn fra Entur (f.eks. '7' -> 'Moum-Ambjørnrød'). Beholder gamle navn ved feil."""
    import urllib.request
    sti = WEB / "linjer.json"
    try:
        q = json.dumps({"query": '{ lines(codespaceId:"OST"){ lineRef publicCode lineName } }'}).encode()
        req = urllib.request.Request("https://api.entur.io/realtime/v2/vehicles/graphql", data=q, headers={
            "Content-Type": "application/json", "ET-Client-Name": "privat-ostfold-busslogger-github"})
        with urllib.request.urlopen(req, timeout=30) as r:
            linjer = json.loads(r.read())["data"]["lines"]
        navn = {l["publicCode"]: l["lineName"] for l in linjer
                if l.get("publicCode") and (l.get("lineRef") or "").startswith("OST:Line:1_")}
    except Exception as e:
        print("Klarte ikke hente linjenavn:", e)
        navn = json.loads(sti.read_text(encoding="utf-8")) if sti.exists() else {}
    for l, m in OP.linje_meta().items():          # tog, ferjer og ekspressbusser (lært av loggeren)
        if m.get("navn") and not navn.get(l):
            navn[l] = m["navn"]
    return navn


# ---- Flåten (busphoto.eu, Nobina Nedre Glomma, levert 2023) ----
FLATE = list(range(1538, 1602)) + list(range(1602, 1621)) + list(range(1651, 1716))
TYPENAVN = {"rod-kort": "Rød kort", "rod-lang": "Rød lang", "gronn-kort": "Grønn kort",
            "gronn-lang": "Grønn lang", "innleid": "Innleid/lånt", "ukjent": "Ukjent",
            **{k: v[0] for k, v in OP.SELSKAP.items() if k != "nobina"}}


def avvik_dag(d, arkiv_tur):
    """Alle avvik for en dag i dag-JSON-format, slått sammen fra tre kilder:
    1) SIRI-ET logget gjennom dagen (data/avvik), 2) Enturs arkiv dagen etter (innstilt-flagget),
    3) ØKTs trafikkmeldinger (data/okt). Samme tur telles én gang (samme tur-id, eller samme linje og avgang)."""
    ut, ider, lin_avg = [], set(), set()
    for a in les_csv(DATA / "avvik" / f"{d}.csv"):
        if a.get("type") not in ("innstilt", "delvis", "ekstra") or a.get("linje") not in LINJER:
            continue
        k = kort(a["journey_key"])
        ut.append([k, a["linje"], a["avgang"], a.get("fra") or "", a.get("til") or "",
                   a["type"], tall(a.get("stopp_innstilt")), tall(a.get("stopp_totalt")),
                   a.get("registrert") or "", a.get("ankomst") or "",
                   a.get("operator") or "nobina"])
        ider.add(k); lin_avg.add((a["linje"], a["avgang"]))
    for jk, v in arkiv_tur.items():
        if v["dato"] != d or not v["innstilt"]:
            continue
        k = kort(jk)
        if k in ider or (v["linje"], v["avgang"]) in lin_avg:
            continue
        ut.append([k, v["linje"], v["avgang"], v.get("fra") or "", v.get("til") or "", "innstilt", None, None, "",
                   v.get("ank_plan") or "", v.get("op") or OP.fra_ref("", "OST", v["linje"])])
        ider.add(k); lin_avg.add((v["linje"], v["avgang"]))
    for r in les_csv(DATA / "okt" / f"{d}.csv"):
        if r.get("linje") not in LINJER or (r["linje"], r["avgang"]) in lin_avg:
            continue
        ut.append(["okt:" + r["id"], r["linje"], r["avgang"], r.get("fra") or "", "", r.get("type") or "innstilt",
                   None, None, r.get("publisert") or "", "", OP.fra_ref("", "OST", r["linje"])])
        lin_avg.add((r["linje"], r["avgang"]))
    ut.sort(key=lambda a: (a[2] < "04:00", a[2], a[1]))
    return ut


def tur_tid(d, t, arkiv_tur):
    """(start, slutt) for en logget tur som 'ÅÅÅÅ-MM-DDTHH:MM:SS'. Arkivtider brukes når de finnes."""
    a = arkiv_tur.get(t["journey_key"])
    if a and a["start"]:
        start = a["start"][:19]
    elif t.get("avgang"):
        dd = datetime.fromisoformat(d) + (timedelta(days=1) if t["avgang"] < "04:00" else timedelta())
        start = f"{dd:%Y-%m-%d}T{t['avgang']}:00"
    else:
        start = t["forste_sett"][:19]
    slutt = (a["slutt"][:19] if a and a["slutt"] else avgrens_sist(t))
    if slutt < start:
        slutt = start
    return start, slutt


def _dt(s):
    return datetime.fromisoformat(s[:19])


PAUSE_MIN = 30      # opphold på minst så mange minutter mellom to turer regnes som pause (lading/depot)


def bussdager(alle_turer, arkiv_tur, dager):
    """{dato: {buss: [(start, slutt, linje, avgang, fra, til), ...]}} sortert på start."""
    ut = {}
    for d in dager:
        per = defaultdict(list)
        for t in alle_turer.get(d, []):
            if t["journey_key"].startswith("tidlig|") or not t.get("buss_nr"):
                continue
            s, e = tur_tid(d, t, arkiv_tur)
            per[t["buss_nr"]].append((s, e, t["linje"], t.get("avgang") or "", t.get("fra") or "", t.get("til") or ""))
        for lst in per.values():
            lst.sort()
        ut[d] = dict(per)
    return ut


def bygg_lading(alle_turer, arkiv_tur, i_dag):
    """Pauser midt i driftsdagen per buss. Elbussene (røde) må lade, biogassbussene (grønne) er kontrollgruppe."""
    dager = sorted(alle_turer)[-15:]
    bd = bussdager({d: [t for t in alle_turer[d] if selskap(t) == "nobina"] for d in dager}, arkiv_tur, dager)
    per_dag, agg = {}, defaultdict(lambda: {"dager": 0, "turer": 0, "drift_min": 0, "med_pause": 0, "pauser": 0,
                                            "pause_min": 0, "lengste_strekk_min": 0, "turer_per_strekk": 0,
                                            "strekk": 0, "start_time": [0] * 24, "lengder": []})
    forste_logg = min((d for d in alle_turer if alle_turer[d]), default=i_dag)
    for d in dager:
        rader = []
        # første loggedag startet midt på dagen – den teller ikke i snittene
        hel_dag = d < i_dag and d != forste_logg
        for nr, lst in sorted(bd[d].items()):
            # slå sammen overlappende turer (samme buss logget på to turer samtidig)
            blokker, pauser = [], []
            for s, e, linje, avg, fra, til in lst:
                if blokker and (_dt(s) - _dt(blokker[-1][1])).total_seconds() < PAUSE_MIN * 60:
                    b = blokker[-1]
                    b[1] = max(b[1], e); b[2] += 1; b[3].add(linje); b[5] = til
                else:
                    if blokker:
                        p0 = blokker[-1][1]
                        pauser.append([p0[11:16], s[11:16], round((_dt(s) - _dt(p0)).total_seconds() / 60),
                                       blokker[-1][5], fra])
                    blokker.append([s, e, 1, {linje}, fra, til])
            if not blokker:
                continue
            type_ = busstype(nr)
            rader.append([nr, type_, blokker[0][0][11:16], blokker[-1][1][11:16], len(lst),
                          [[b[0][11:16], b[1][11:16], b[2], sorted(b[3], key=lambda x: (len(x), x))] for b in blokker],
                          pauser])
            if not hel_dag or len(lst) < 3:
                continue                                    # bare hele dager i snittene
            a = agg[type_]
            a["dager"] += 1
            a["turer"] += len(lst)
            a["drift_min"] += (_dt(blokker[-1][1]) - _dt(blokker[0][0])).total_seconds() / 60
            a["med_pause"] += bool(pauser)
            a["pauser"] += len(pauser)
            for p in pauser:
                a["pause_min"] += p[2]
                a["lengder"].append(p[2])
                a["start_time"][int(p[0][:2])] += 1
            lengste = max(blokker, key=lambda b: _dt(b[1]) - _dt(b[0]))
            a["lengste_strekk_min"] += (_dt(lengste[1]) - _dt(lengste[0])).total_seconds() / 60
            a["turer_per_strekk"] += sum(b[2] for b in blokker)
            a["strekk"] += len(blokker)
        per_dag[d] = rader
    typer = {}
    for type_, a in agg.items():
        n = a["dager"]
        if not n:
            continue
        lengder = sorted(a["lengder"])
        typer[type_] = {
            "bussdager": n,
            "turer": round(a["turer"] / n, 1),
            "drift_t": round(a["drift_min"] / n / 60, 1),
            "andel_pause": round(100 * a["med_pause"] / n),
            "pauser": round(a["pauser"] / n, 2),
            "pause_snitt": round(a["pause_min"] / a["pauser"]) if a["pauser"] else None,
            "pause_median": lengder[len(lengder) // 2] if lengder else None,
            "lengste_strekk_t": round(a["lengste_strekk_min"] / n / 60, 1),
            "turer_per_strekk": round(a["turer_per_strekk"] / a["strekk"], 1) if a["strekk"] else None,
            "start_time": a["start_time"],
        }
    vis = [d for d in dager if per_dag.get(d)][-7:]
    return {"pause_min": PAUSE_MIN, "dager": vis, "typer": typer, "per_dag": {d: per_dag[d] for d in vis}}


def bygg_idag(alle_turer, arkiv_tur, dager_avvik, i_dag):
    """Dagens rariteter og rekorder til forsiden, per selskap. Nettsiden slår sammen selskapene som er valgt
    (beste «mest forsinket», «flest turer» osv. blant dem). Toppnivået er Nobina, som før."""
    selskaper = sorted({selskap(t) for t in alle_turer.get(i_dag, [])})
    per = {}
    for sk in selskaper:
        filt = {d: [t for t in lst if selskap(t) == sk] for d, lst in alle_turer.items()}
        per[sk] = _idag_for(filt, arkiv_tur, dager_avvik if sk == "nobina" else [], i_dag, tog=er_tog(sk))
    if dager_avvik and i_dag in dager_avvik:     # innstilte i dag, per selskap
        inn = [a for a in avvik_dag(i_dag, arkiv_tur) if a[5] == "innstilt"]
        for sk in {a[10] for a in inn}:
            mine = [a for a in inn if a[10] == sk]
            per.setdefault(sk, {"busser": 0, "turer": 0, "punkter": []})
            if sk != "nobina":
                linjer = Counter(a[1] for a in mine)
                l, ln = linjer.most_common(1)[0]
                per[sk]["punkter"].append({"type": "innstilt", "ikon": "⚠", "v": len(mine), "tekst": f"{len(mine)} innstilte turer i dag"
                                           + (f", flest på linje {OP.vis_linje(l)} ({ln})" if len(linjer) > 1 and ln >= 2 else "")})
    ut = dict(per.get("nobina") or {"busser": 0, "turer": 0, "punkter": []})
    ut["dato"], ut["per"] = i_dag, per
    return ut


def _idag_for(alle_turer, arkiv_tur, dager_avvik, i_dag, tog=False):
    turer = [t for t in alle_turer.get(i_dag, []) if t.get("buss_nr") and not t["journey_key"].startswith("tidlig|")]
    ut = {"busser": 0 if tog else len({t["buss_nr"] for t in turer}), "turer": len(turer), "punkter": []}
    if not turer:
        return ut
    tidligere = [d for d in sorted(alle_turer) if d < i_dag and alle_turer[d]]   # dager med bussnummer
    # snitt antall busser på samme dagtype
    dt = dagtype(i_dag)[0]
    like = [len({t["buss_nr"] for t in alle_turer[d]}) for d in tidligere
            if dagtype(d)[0] == dt and alle_turer[d]] if not tog else []
    ut["snitt_busser"] = round(sum(like) / len(like)) if like else None
    P = ut["punkter"]

    # mest forsinket akkurat nå / i dag (maks forsinkelse, ser bort fra åpenbare feil over 60 min)
    best = None
    for t in turer:
        a = arkiv_tur.get(t["journey_key"])
        if a and a.get("maks") is not None:
            f = a["maks"]
        else:   # sanntid kan gi enkeltstående hopp – maks godtas bare litt over siste observerte forsinkelse
            siste, maks = tall(t.get("siste_forsinkelse")), tall(t.get("maks_forsinkelse"))
            f = None if siste is None else max(siste, min(maks if maks is not None else siste, siste + 600))
        if f is not None and f <= 3600 and (best is None or f > best[0]):
            best = (f, t)
    if best and best[0] >= 300:
        t = best[1]
        P.append({"type": "forsinket", "ikon": "⏱", "v": best[0], "tekst": f"Mest forsinket: linje {OP.vis_linje(t['linje'])} kl. {t.get('avgang') or '?'}"
                  + (f" mot {t['til']}" if t.get('til') else "") + f", {round(best[0] / 60)} min forsinket",
                  "buss": t["buss_nr"], "linje": t["linje"]})
    if tog:                       # tognummer er turer, ikke kjøretøy: resten gir ikke mening for tog
        return ut

    # flest turer i dag + rekord
    teller = Counter(t["buss_nr"] for t in turer)
    nr, n = teller.most_common(1)[0]
    rekord = 0
    for d in tidligere:
        c = Counter(t["buss_nr"] for t in alle_turer[d] if not t["journey_key"].startswith("tidlig|"))
        if c:
            rekord = max(rekord, c.most_common(1)[0][1])
    P.append({"type": "flest", "ikon": "🏆", "v": n, "tekst": f"Flest turer: {kalt(nr)} med {n} tur{'er' if n != 1 else ''}"
              + (" – ny rekord!" if tidligere and n > rekord else (f" (rekord {rekord})" if rekord else "")), "buss": nr})

    # første buss ute
    forst = min(turer, key=lambda t: tur_tid(i_dag, t, arkiv_tur)[0])
    s = tur_tid(i_dag, forst, arkiv_tur)[0]
    P.append({"type": "forst", "ikon": "🌅", "v": s[11:16] if s[11:16] >= "03:00" else "9" + s[11:16],
              "tekst": f"Først ute: {kalt(forst['buss_nr'])} på linje {OP.vis_linje(forst['linje'])} kl. {s[11:16]}",
              "buss": forst["buss_nr"]})

    # lengst i drift
    bd = bussdager(alle_turer, arkiv_tur, [i_dag])[i_dag]
    if bd:
        lengst = max(bd.items(), key=lambda kv: _dt(kv[1][-1][1]) - _dt(kv[1][0][0]))
        timer = (_dt(lengst[1][-1][1]) - _dt(lengst[1][0][0])).total_seconds() / 3600
        if timer >= 6:
            P.append({"type": "lengst", "ikon": "🔋", "v": round(timer, 2), "tekst": f"Lengst i drift: {kalt(lengst[0])}, {lengst[1][0][0][11:16]}–{lengst[1][-1][1][11:16]} "
                      f"({str(round(timer, 1)).replace('.', ',')} t)", "buss": lengst[0]})

    # lånte/innleide busser
    innleid = sorted({t["buss_nr"] for t in turer if busstype(t["buss_nr"]) in ("innleid", "ukjent")})
    for b in innleid[:4]:
        linjer = sorted({t["linje"] for t in turer if t["buss_nr"] == b}, key=lambda x: (len(x), x))
        P.append({"type": "innleid", "ikon": "🔁", "tekst": f"Lånt/innleid buss {b} kjører linje {', '.join(linjer)}", "buss": b})

    # uvanlig busstype på en linje (under 8 % av linjens turer de siste 30 dagene, minst 40 turer)
    hist = defaultdict(Counter)
    for d in tidligere[-30:]:
        for t in alle_turer[d]:
            hist[t["linje"]][busstype(t["buss_nr"])] += 1
    sett = set()
    for t in turer:
        ty, h = busstype(t["buss_nr"]), hist.get(t["linje"])
        if not h or ty in ("innleid", "ukjent") or (t["buss_nr"], t["linje"]) in sett:
            continue
        tot = sum(h.values())
        if tot >= 40 and h[ty] / tot < 0.08:
            sett.add((t["buss_nr"], t["linje"]))
            P.append({"type": "uvanlig", "ikon": "👀", "tekst": f"Uvanlig: {TYPENAVN.get(ty, ty)} {OP.vis_nr(t['buss_nr'])} på linje {OP.vis_linje(t['linje'])} "
                      f"(bare {round(100 * h[ty] / tot)} % av turene der)", "buss": t["buss_nr"], "linje": t["linje"]})
            if len(sett) >= 4:
                break

    # tilbake etter fravær / sett for første gang
    if len(tidligere) >= 7:
        sist_sett = {}
        for d in tidligere:
            for t in alle_turer[d]:
                sist_sett[t["buss_nr"]] = d
        for b in sorted({t["buss_nr"] for t in turer}):
            if busstype(b) in ("innleid", "ukjent"):
                continue
            if b not in sist_sett and len(tidligere) >= 14:
                P.append({"type": "ny", "ikon": "✨", "tekst": f"{kalt(b).capitalize()} er sett for første gang siden loggingen startet", "buss": b})
            elif b in sist_sett:
                borte = (date.fromisoformat(i_dag) - date.fromisoformat(sist_sett[b])).days
                if borte >= 4:
                    P.append({"type": "tilbake", "ikon": "👋", "tekst": f"{kalt(b).capitalize()} er tilbake etter {borte} dager borte", "buss": b})

    # innstilte i dag
    if i_dag in dager_avvik:
        inn = [a for a in avvik_dag(i_dag, arkiv_tur) if a[5] == "innstilt" and a[10] == "nobina"]
        if inn:
            linjer = Counter(a[1] for a in inn)
            l, ln = linjer.most_common(1)[0]
            P.append({"type": "innstilt", "ikon": "⚠", "v": len(inn), "tekst": f"{len(inn)} innstilte turer i dag" + (f", flest på linje {l} ({ln})" if len(linjer) > 1 and ln >= 2 else "")})
    return ut


TEMP_GRUPPER = [("Under −5 °C", -99, -5), ("−5 til 0 °C", -5, 0), ("0 til 5 °C", 0, 5), ("Over 5 °C", 5, 99)]


def les_vaer():
    v = {}
    for p in sorted((DATA / "vaer").glob("????-??.csv")):
        for r in les_csv(p):
            v[r["tid"]] = r
    return v


def vaerklasse(r):
    if not r:
        return None
    temp, ned, sno = tall_f(r.get("temp")), tall_f(r.get("nedbor")) or 0, tall_f(r.get("sno")) or 0
    if sno >= 0.1 or (ned >= 0.2 and temp is not None and temp <= 0.5):
        return "Snø"
    if ned >= 0.2:
        return "Regn"
    return "Opphold"


def tall_f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def bygg_vaer(arkiv_tur, alle_turer, i_dag):
    vaer = les_vaer()
    if not vaer:
        return None
    # baseline: snitt forsinkelse per linje, time og dagtype, så værvirkningen ikke blandes med rushtid
    turer = []
    for k, a in arkiv_tur.items():
        if a["innstilt"] or a["ank"] is None or not a["start"] or a["dato"] >= i_dag:
            continue
        if abs(a["ank"]) > 3600:
            continue
        time_ = a["start"][:13] + ":00"
        turer.append((k, a, vaer.get(time_)))
    base = defaultdict(lambda: [0, 0])
    for k, a, _ in turer:
        b = base[(a["linje"], a["start"][11:13], dagtype(a["dato"])[0])]
        b[0] += a["ank"]; b[1] += 1
    # busstype per tur fra loggen
    typ = {}
    for d, lst in alle_turer.items():
        for t in lst:
            typ[t["journey_key"]] = busstype(t["buss_nr"])
    klasser, temp, typer = defaultdict(lambda: [0, 0, 0, 0]), defaultdict(lambda: [0, 0, 0, 0]), defaultdict(lambda: defaultdict(lambda: [0, 0]))
    dager = defaultdict(lambda: [0, 0, 0, 0])      # turer, sum_ank, n_sent, innstilt
    for k, a, r in turer:
        b = base[(a["linje"], a["start"][11:13], dagtype(a["dato"])[0])]
        rest = a["ank"] - b[0] / b[1] if b[1] >= 5 else None
        dd = dager[a["dato"]]
        dd[0] += 1; dd[1] += a["ank"]; dd[2] += a["ank"] > 180
        if r is None or rest is None:
            continue
        kl = vaerklasse(r)
        for grupper, nokkel in ((klasser, kl),):
            g = grupper[nokkel]
            g[0] += 1; g[1] += a["ank"]; g[2] += rest; g[3] += a["ank"] > 180
        t = tall_f(r.get("temp"))
        if t is not None:
            tg = next(n for n, lo, hi in TEMP_GRUPPER if lo <= t < hi)
            g = temp[tg]
            g[0] += 1; g[1] += a["ank"]; g[2] += rest; g[3] += a["ank"] > 180
            ty = typ.get(k)
            if ty and ty not in ("ukjent",):
                x = typer[ty][tg]
                x[0] += 1; x[1] += rest
    for k, a in arkiv_tur.items():
        if a["innstilt"] and a["dato"] < i_dag:
            dager[a["dato"]][3] += 1
    per_dag = []
    for d in sorted(dager):
        timer = [vaer.get(f"{d}T{h:02d}:00") for h in range(24)]
        timer = [x for x in timer if x]
        if not timer:
            continue
        temps = [tall_f(x["temp"]) for x in timer if tall_f(x["temp"]) is not None]
        dd = dager[d]
        per_dag.append([d, min(temps) if temps else None, max(temps) if temps else None,
                        round(sum(temps) / len(temps), 1) if temps else None,
                        round(sum(tall_f(x["nedbor"]) or 0 for x in timer), 1),
                        round(sum(tall_f(x["sno"]) or 0 for x in timer), 1),
                        max((tall_f(x["snodybde"]) or 0 for x in timer), default=0),
                        max((tall_f(x["vind"]) or 0 for x in timer), default=0),
                        dd[0], round(dd[1] / dd[0] / 60, 1) if dd[0] else None,
                        round(100 * dd[2] / dd[0]) if dd[0] else None, dd[3]])

    def rad(navn, g):
        return [navn, g[0], round(g[1] / g[0] / 60, 1), round(g[2] / g[0] / 60, 2), round(100 * g[3] / g[0])] if g[0] else [navn, 0, None, None, None]
    siste = max(vaer)
    naa = vaer[siste]
    return {
        "kilde": "Open-Meteo (modelldata, bl.a. MET Norway) – CC BY 4.0", "sted": "Nedre Glomma (Rolvsøy)",
        "naa": [siste, tall_f(naa["temp"]), tall_f(naa["nedbor"]), tall_f(naa["sno"]), tall_f(naa["snodybde"]), tall_f(naa["vind"]), tall(naa["kode"])],
        "dager": per_dag,
        "klasser": [rad(n, klasser[n]) for n in ("Opphold", "Regn", "Snø")],
        "temp": [rad(n, temp[n]) for n, _, _ in TEMP_GRUPPER],
        "typer": {ty: [[n, v[n][0], round(v[n][1] / v[n][0] / 60, 2) if v[n][0] else None] for n, _, _ in TEMP_GRUPPER]
                  for ty, v in typer.items()},
    }


def bygg_strekning(i_dag):
    filer = sorted((DATA / "strekning").glob("????-??-??.csv"))[-30:]
    if not filer:
        return None
    try:
        stopp = json.loads((DATA / "meta" / "stopp.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stopp = {}
    agg = defaultdict(lambda: [0, 0, 0, 0])
    for p in filer:
        for r in les_csv(p):
            if r["fra"] not in stopp or r["til"] not in stopp or r["linje"] in UTELATTE_LINJER:
                continue
            x = agg[(r["linje"], r["fra"], r["til"], r["periode"], r["dagtype"])]
            x[0] += int(r["n"]); x[1] += int(r["sum_tapt"]); x[2] += int(r["sum_plan"]); x[3] += int(r["n_sent"])
    brukt, idx = [], {}

    def i(q):
        if q not in idx:
            idx[q] = len(brukt)
            s = stopp[q]
            brukt.append([s[0], s[1], s[2], q.rsplit(":", 1)[-1]])   # navn, posisjon, quay-nummer (til veigeometrien)
        return idx[q]
    perioder = ["morgen", "dag", "ettermiddag", "kveld"]
    rader = []
    for (linje, fra, til, per, dt), x in sorted(agg.items()):
        if x[0] < 3:
            continue
        rader.append([linje, i(fra), i(til), perioder.index(per) if per in perioder else 3, 0 if dt == "hverdag" else 1,
                      x[0], x[1], x[2], x[3]])
    return {"fra": filer[0].stem, "til": filer[-1].stem, "dager": len(filer), "perioder": perioder,
            "stopp": brukt, "rader": rader}


def _min(hhmm):
    h, m = int(hhmm[:2]), int(hhmm[3:5])
    return h * 60 + m + (1440 if h < 4 else 0)


def _tur_rader(alle_turer, arkiv_tur, d):
    """Loggede turer en dag som (avgang_min, ankomst_min, kort-id, buss, linje, avgang, ankomst, fra, til)."""
    rader = []
    for t in alle_turer.get(d, []):
        if t["journey_key"].startswith("tidlig|") or not t.get("avgang") or not t.get("buss_nr"):
            continue
        a = arkiv_tur.get(t["journey_key"])
        ank = (a.get("ank_plan") if a else "") or t.get("ankomst") or ""
        try:
            dep = _min(t["avgang"]); arr = _min(ank) if ank else dep + 30
        except ValueError:
            continue
        rader.append((dep, arr, kort(t["journey_key"]), t["buss_nr"], t["linje"], t["avgang"], ank, t.get("fra") or "", t.get("til") or ""))
    return sorted(rader)


def _overganger(rader, for_min=None):
    """Par (tur A, tur B) der samme buss kjørte B rett etter A (opphold -10..90 min)."""
    per = defaultdict(list)
    for r in rader:
        if for_min is None or r[0] < for_min:
            per[r[3]].append(r)
    ut = []
    for lst in per.values():
        for a, c in zip(lst, lst[1:]):
            if -10 <= c[0] - a[1] <= 90:
                ut.append((a[2], c[2]))
    return ut


ALT_MIN_P = 20            # alternative forgjengere må ha gått foran turen minst så mange prosent av gangene
UKEDAG_VARIANTER = (1.0, 2.0, 4.0)   # hvor mye mer samme ukedag teller; nattetesten velger


def lag_omlop(dag_rader, vekter, min_andel=0.3):
    """Setter sammen omløp fra flere dager. Hver dag teller med sin vekt (nyere og mer lik i dag = tyngre).
    En overgang A→B godtas når den utgjør minst min_andel både av dagene A ble kjørt og dagene B ble kjørt,
    og hver tur får høyst én forgjenger og én etterfølger (sterkeste overganger velges først)."""
    W, S, N = defaultdict(float), defaultdict(float), Counter()
    for d, w in vekter.items():
        for r in dag_rader[d]:
            S[r[2]] += w
        for a, c in set(_overganger(dag_rader[d])):
            W[(a, c)] += w; N[(a, c)] += 1
    kand = []
    for (a, c), w in W.items():
        andel = min(w / S[a], w / S[c])
        if andel >= min_andel:
            kand.append((andel, w, a, c))
    kand.sort(reverse=True)
    neste, forrige = {}, {}
    for andel, w, a, c in kand:
        if a in neste or c in forrige:
            continue
        p = round(100 * w / max(S[a], S[c]))
        neste[a] = [c, p, N[(a, c)]]; forrige[c] = [a, p, N[(a, c)]]
    # alternative forgjengere: andre turer som har gått rett før turen enkelte dager (brukes til «eller buss X»)
    alt = defaultdict(list)
    for (a, c), w in W.items():
        if forrige.get(c, [None])[0] == a:
            continue
        p = round(100 * w / max(S[a], S[c]))
        if p >= ALT_MIN_P:
            alt[c].append([a, p, N[(a, c)]])
    alt = {c: sorted(v, key=lambda x: -x[1])[:2] for c, v in alt.items()}
    return neste, forrige, alt


FERIE_LAN = 0.15          # vanlige hverdager teller så mye på skoleferiedager (feriedagene tar over når de logges)


def _historikk(kandidater, dt, ref, ukedag=1.0, maks=12):
    """Historiske dager for dagtypen dt med vekter (nyere = tyngre, se _vekter). Vanlige hverdager lærer bare
    av vanlige hverdager, og helligdager telles som søndager. Skoleferie lærer av feriedager og låner i tillegg
    vanlige hverdager med lav vekt, så det finnes et omløp fra første feriedag."""
    egne = sorted(d for d in kandidater if dagtype(d)[0] == dt)[-maks:]
    vekter = _vekter(egne, ref, ukedag) if egne else {}
    if dt == "ferie":
        lan = sorted(d for d in kandidater if dagtype(d)[0] == "hverdag")[-maks:]
        for d, w in (_vekter(lan, ref, ukedag) if lan else {}).items():
            vekter[d] = w * FERIE_LAN
    return vekter


def _laeringsrader(rader, vekter, dt):
    """Turene hver historiske dag bidrar med. Når skoleferien har egne logget dager, tas lånte hverdager bare
    med for turer som også har gått i ferien (skoleturer faller bort, og bussen går rett videre til neste tur)."""
    egne = [d for d in vekter if dagtype(d)[0] == dt]
    if dt != "ferie" or not egne:
        return {d: rader[d] for d in vekter}
    kjent = {r[2] for d in egne for r in rader[d]}
    return {d: rader[d] if d in egne else [r for r in rader[d] if r[2] in kjent] for d in vekter}


def _vekter(dager, ref, ukedag=1.0):
    """Nyere dager teller mer: 1, 0.8, 0.64 … etter avstand i rekkefølge fra referansedagen.
    Med ukedag > 1 teller dager med samme ukedag som referansedagen så mange ganger mer."""
    rang = sorted(dager, key=lambda d: abs((date.fromisoformat(d) - date.fromisoformat(ref)).days))
    wd = date.fromisoformat(ref).weekday()
    return {d: 0.8 ** i * (ukedag if date.fromisoformat(d).weekday() == wd else 1.0) for i, d in enumerate(rang)}


def _alternativ(sti, buss, alt, forrige, kjent):
    """Nest beste buss: en annen forgjenger for turen, eller for et ledd på veien bakover, fulgt til en kjent buss."""
    beste = None
    for node in sti[:-1]:
        for a2, p, n in alt.get(node, []):
            if a2 in sti:
                continue
            b2 = kjent.get(a2) or _sti_til_kjent(a2, forrige, kjent)[0]
            if b2 and b2 != buss and (beste is None or p > beste[1]):
                beste = (b2, p)
    return beste


def _sti_til_kjent(tid, forrige, kjent, maks=15):
    """Går bakover i omløpet fra turen til siste tur med kjent buss. Gir (buss, kjent_tur, steg, laveste p, minste antall dager, turer på veien)."""
    cur, steg, pmin, nmin, sti = tid, 0, 100, 99, [tid]
    while cur in forrige and steg < maks:
        a, p, n = forrige[cur]
        steg += 1; pmin = min(pmin, p); nmin = min(nmin, n); sti.append(a)
        if a in kjent:
            return kjent[a], a, steg, pmin, nmin, sti
        cur = a
    return None, None, steg, pmin, nmin, sti


def bygg_omlop(alle_turer, arkiv_tur, i_dag, ukedag=1.0):
    """Omløp per dagtype for nettsiden. For dagens dagtype vektes historiske dager også etter hvor like
    overgangene deres er det som allerede er kjørt i dag."""
    ut = {}
    rader = {d: _tur_rader(alle_turer, arkiv_tur, d) for d in alle_turer if alle_turer[d]}
    dt_idag = dagtype(i_dag)[0]
    idag_ov = set(_overganger(rader.get(i_dag, [])))
    kandidater = [d for d in rader if d < i_dag and len(rader[d]) > 100]
    for dt in DAGTYPER:
        vekter = _historikk(kandidater, dt, i_dag, ukedag)
        hist = sorted(vekter)
        egne = [d for d in hist if dagtype(d)[0] == dt]
        if not hist:
            ut[dt] = {"dagtype": dt, "dager": [], "egne": 0, "turer": {}, "forrige": {}, "neste": {}, "alt": {}, "omlop": []}
            continue
        bruk = _laeringsrader(rader, vekter, dt)
        likhet = {}
        if dt == dt_idag and idag_ov:
            for d in hist:
                ov = set(_overganger(bruk[d])); start = {a for a, _ in ov}
                mulige = [x for x in idag_ov if x[0] in start]
                lik = sum(x in ov for x in mulige) / len(mulige) if mulige else 0.5
                likhet[d] = round(100 * lik)
                vekter[d] *= 0.05 + lik
        neste, forrige, alt = lag_omlop(bruk, vekter)
        turer = {}
        for d in hist:
            for r in bruk[d]:
                turer[r[2]] = [r[4], r[5], r[6], r[7], r[8]]
        # nummerer omløpene etter første avgang
        starter = sorted((t for t in turer if t not in forrige and t in neste), key=lambda t: (_min(turer[t][1]), t))
        omlop = []
        for st in starter:
            kjede, cur = [st], st
            while cur in neste and len(kjede) < 80:
                cur = neste[cur][0]; kjede.append(cur)
            omlop.append(kjede)
        ut[dt] = {"dagtype": dt, "dager": hist, "egne": len(egne), "vekter": {d: round(w, 3) for d, w in vekter.items()},
                  "ukedag": ukedag, "likhet": likhet, "turer": turer, "forrige": forrige, "neste": neste,
                  "alt": alt, "omlop": omlop}
    return ut


def _evaluer(rader, testdager, ukedag):
    """Etterprøver prognosen på testdagene slik nettsiden lager den. Gir (dager, kalibrering, tot, gj, ri)."""
    kal = defaultdict(lambda: [0, 0])
    dager_ut, TOT, GJ, RI = [], 0, 0, 0
    for d in testdager:
        dt = dagtype(d)[0]
        vekter = _historikk([x for x in rader if x != d], dt, d, ukedag)
        if not vekter:
            continue
        neste, forrige, alt = lag_omlop(_laeringsrader(rader, vekter, dt), vekter)
        dag = rader[d]
        tot = gj = ri = 0
        for t0 in range(6 * 60, 21 * 60 + 1, 30):
            kjente = [r for r in dag if r[0] < t0]
            kjent = {r[2]: r[3] for r in kjente}
            siste = {}
            for r in kjente:
                siste[r[3]] = r[2]
            for r in dag:
                if not (t0 <= r[0] < t0 + 120):
                    continue
                tot += 1
                b, a, steg, pmin, nmin, sti = _sti_til_kjent(r[2], forrige, kjent)
                if not b:
                    continue
                if siste.get(b) not in sti:
                    k = "avvik"
                else:
                    k = f"{min(steg, 3)}|{'s' if pmin >= 90 and nmin >= 2 else 'u'}"
                kal[k][0] += 1; kal[k][1] += b == r[3]
                gj += 1; ri += b == r[3]
                if k == "avvik" or k.endswith("|u"):
                    al = _alternativ(sti, b, alt, forrige, kjent)
                    if al:
                        ka = kal["alt|avvik" if k == "avvik" else "alt|u"]
                        ka[0] += 1; ka[1] += al[0] == r[3]
        dager_ut.append([d, tot, gj, ri])
        TOT += tot; GJ += gj; RI += ri
    return dager_ut, kal, TOT, GJ, RI


def bygg_treff(alle_turer, arkiv_tur, i_dag, arkivdager=0):
    """Etterprøver omløpsprognosen på de siste fullførte dagene, slik nettsiden lager den:
    omløpet læres bare fra andre dager med samme dagtype (se _historikk), og hvert 30. minutt gjettes bussen på turene
    de neste to timene ved å gå bakover i omløpet til siste tur med kjent buss (på tvers av linjer).
    Gir treffprosent etter antall ledd, hvor sikre overgangene er, om bussen har gått ut av omløpet,
    og hvor ofte «eller buss X»-alternativet stemmer. Prøver også om samme ukedag bør telle mer,
    og velger det bare hvis det gir flere riktige gjetninger. Regnes én gang per dag (bare fullførte dager inngår)."""
    rader = {d: _tur_rader(alle_turer, arkiv_tur, d) for d in alle_turer if d < i_dag and alle_turer[d]}
    rader = {d: r for d, r in rader.items() if len(r) > 200}
    if len(rader) < 2:
        return None
    nokkel = f"{i_dag}|{arkivdager}|" + ",".join(f"{d}:{len(r)}" for d, r in sorted(rader.items()))
    try:
        gammel = json.loads((WEB / "treff.json").read_text(encoding="utf-8"))
        if gammel.get("nokkel") == nokkel:
            return gammel
    except (OSError, ValueError):
        pass
    testdager = sorted(rader)[-7:]
    # kan samme ukedag i det hele tatt testes? (en testdag må ha minst én annen dag med samme ukedag)
    testbar = any(any(x != d and date.fromisoformat(x).weekday() == date.fromisoformat(d).weekday() for x in rader)
                  for d in testdager)
    resultat = {}
    for f in (UKEDAG_VARIANTER if testbar else (1.0,)):
        resultat[f] = _evaluer(rader, testdager, f)
    valgt = 1.0
    for f, r in resultat.items():                      # krev minst 0,5 prosentpoeng flere riktige for å bytte
        if r[4] > resultat[valgt][4] + 0.005 * max(1, r[2]):
            valgt = f
    dager_ut, kal, tot, gj, ri = resultat[valgt]
    if not dager_ut:
        return None
    return {"metode": "omløp", "nokkel": nokkel, "dager": dager_ut, "historikk_dager": len(rader),
            "ukedag": {"valgt": valgt, "testbar": testbar,
                       "resultat": {str(f): [r[2], r[3], r[4]] for f, r in resultat.items()}},
            "kalibrering": {k: [v[0], round(100 * v[1] / v[0])] for k, v in sorted(kal.items()) if v[0] >= 20}}


def bygg_flate(alle_turer, dager_turer, i_dag):
    """Alle busser i flåten + andre som er sett: sist sett, turer og dager i drift siste 30 dager."""
    fra30 = (date.fromisoformat(i_dag) - timedelta(days=29)).isoformat()
    info = {}
    for d, turer in alle_turer.items():
        for t in turer:
            nr = t["buss_nr"]
            x = info.setdefault(nr, {"forste": "", "sist": "", "linje": "", "turer": 0, "dager": set()})
            f, s = t["forste_sett"][:19], avgrens_sist(t)
            if not x["forste"] or f < x["forste"]:
                x["forste"] = f
            if s > x["sist"]:
                x["sist"], x["linje"] = s, t["linje"]
            if d >= fra30:
                x["turer"] += 1
                x["dager"].add(d)
    try:   # busser som bare finnes i dager vedlikehold.py har pakket bort
        for nr, (forste, sist, linje) in json.loads((DATA / "meta" / "sist_sett.json").read_text(encoding="utf-8")).items():
            x = info.setdefault(nr, {"forste": forste, "sist": sist, "linje": linje, "turer": 0, "dager": set()})
            x["forste"] = min(x["forste"] or forste, forste)
    except (OSError, ValueError):
        pass
    # bare ekte kjøretøy: ikke tognummer, tur-ID-er (Vy Express o.l.) eller ødelagte ID-er
    andre = [n for n in info if not (n.isdigit() and int(n) in FLATE)
             and ":" not in n and OP.har_vognnr(OP.selskap_for_nr(n))]
    nr_liste = [str(n) for n in FLATE] + sorted(andre, key=lambda n: (OP.selskap_for_nr(n) != "nobina", OP.selskap_for_nr(n),
                                                                         len(OP.vis_nr(n)), OP.vis_nr(n)))
    busser = []
    for nr in nr_liste:
        x = info.get(nr)
        busser.append([nr, busstype(nr), x["sist"] if x else "", x["forste"] if x else "", x["turer"] if x else 0,
                       len(x["dager"]) if x else 0, x["linje"] if x else ""])
    fra = dager_turer[0] if dager_turer else ""
    try:   # vedlikehold.py husker første loggedag når gamle dager pakkes bort
        fra = min(fra or "9999", (DATA / "meta" / "forste_dag.txt").read_text().strip()) or fra
    except OSError:
        pass
    return {"logget_fra": fra, "i_flaten": len(FLATE), "busser": busser}


def _snitt(sum_, n):
    return round(sum_ / n / 60, 1) if n else None


def bygg_uke(arkiv_tur, alle_turer, dager_avvik, i_dag):
    """Ukesrapporter (ISO-uker) for de siste 8 ukene, fra arkivet (punktlighet, innstillinger)
    og loggen (hvilke busser og busstyper)."""
    buss_for = {}
    for d, turer in alle_turer.items():
        for t in turer:
            buss_for.setdefault(kort(t["journey_key"]), t["buss_nr"])
    uker = defaultdict(lambda: {"turer": 0, "innstilt": 0, "sum": 0, "n": 0, "sent": 0, "dager": set(),
                                "linjer": defaultdict(lambda: [0, 0, 0, 0, 0]),
                                "typer": defaultdict(lambda: [0, 0, 0, 0]), "busser": Counter(),
                                "bussdager": set(), "innstilt_id": set(),
                                # per selskap: turer, innstilt, sum forsinkelse, n, sent, kjøretøy
                                "per": defaultdict(lambda: [0, 0, 0, 0, 0, set()])})
    for k, a in arkiv_tur.items():
        if a["dato"] >= i_dag:
            continue
        u = uker[date.fromisoformat(a["dato"]).strftime("%G-W%V")]
        u["dager"].add(a["dato"])
        sk = a.get("op") or "nobina"
        ps = u["per"][sk]
        ps[0] += 1
        nob = sk == "nobina"             # toppnivået (og ukesrapport-varselet) er Nobina, som før
        u["turer"] += nob
        li = u["linjer"][a["linje"]]
        li[0] += 1
        if a["innstilt"]:
            u["innstilt"] += nob; li[1] += 1; u["innstilt_id"].add(kort(k)); ps[1] += 1
            continue
        if a["ank"] is not None:
            if nob:
                u["sum"] += a["ank"]; u["n"] += 1; u["sent"] += a["ank"] > 180
            ps[2] += a["ank"]; ps[3] += 1; ps[4] += a["ank"] > 180
            li[2] += a["ank"]; li[3] += 1; li[4] += a["ank"] > 180
            nr = buss_for.get(kort(k))
            if nr:
                ty = u["typer"][busstype(nr)]
                ty[0] += 1; ty[1] += a["ank"]; ty[2] += 1; ty[3] += a["ank"] > 180
    # innstillinger logget fra SIRI-ET som ikke finnes i arkivet
    for d in dager_avvik:
        if d >= i_dag:
            continue
        u = uker[date.fromisoformat(d).strftime("%G-W%V")]
        for a in avvik_dag(d, arkiv_tur):
            if a[5] == "innstilt" and a[0] not in u["innstilt_id"]:
                u["innstilt"] += a[10] == "nobina"; u["linjer"][a[1]][1] += 1; u["innstilt_id"].add(a[0])
                u["per"][a[10]][1] += 1
    for d, turer in alle_turer.items():
        if d >= i_dag:
            continue
        u = uker[date.fromisoformat(d).strftime("%G-W%V")]
        if turer:
            u["bussdager"].add(d)
        for t in turer:
            u["busser"][t["buss_nr"]] += 1
            if OP.har_vognnr(selskap(t)):                    # ikke tognumre eller tur-ID-er (Vy Express o.l.)
                u["per"][selskap(t)][5].add(t["buss_nr"])
    ut = []
    for uke in sorted(uker)[-8:]:
        u = uker[uke]
        man = date.fromisoformat(min(u["dager"] | u["bussdager"] or {i_dag}))
        man -= timedelta(days=man.weekday())
        linjer = [[l, x[0], x[1], _snitt(x[2], x[3]), round(100 * x[4] / x[3]) if x[3] else None]
                  for l, x in sorted(u["linjer"].items(), key=lambda kv: (int(kv[0]) if kv[0].isdigit() else 9999, kv[0]))]
        typer = [[ty, TYPENAVN.get(ty, ty), x[0], _snitt(x[1], x[2]), round(100 * x[3] / x[2]) if x[2] else None]
                 for ty, x in sorted(u["typer"].items()) if x[0]]
        ut.append({"uke": uke, "fra": man.isoformat(), "til": (man + timedelta(days=6)).isoformat(),
                   "dager": len(u["dager"]), "bussdager": len(u["bussdager"]), "turer": u["turer"],
                   "innstilt": u["innstilt"], "snitt_min": _snitt(u["sum"], u["n"]) or 0.0,
                   "andel_sent": round(100 * u["sent"] / u["n"]) if u["n"] else 0,
                   "linjer": linjer, "typer": typer,
                   "busser": [[nr, n] for nr, n in u["busser"].most_common(40)],
                   "ant_busser": len({b for b in u["busser"] if OP.selskap_for_nr(b) == "nobina"}),
                   "per": {sk: [x[0], x[1], x[2], x[3], x[4], len(x[5])] for sk, x in sorted(u["per"].items())}})
    return {"uker": ut}


def main():
    global LINJER
    dager_turer = sorted(p.stem for p in DATA.glob("????-??-??.csv"))
    dager_turer = sorted(set(dager_turer) | {p.stem for p in (DATA / "ekstra").glob("????-??-??.csv")})
    dager_arkiv = sorted(p.stem for p in (DATA / "arkiv").glob("????-??-??.csv"))
    dager_avvik = sorted({p.stem for p in (DATA / "avvik").glob("????-??-??.csv")}
                         | {p.stem for p in (DATA / "okt").glob("????-??-??.csv")})
    i_dag = datetime.now().strftime("%Y-%m-%d")
    endret = 0
    if LINJER == ["alle"]:
        funnet = set()
        for d in dager_arkiv[-14:]:
            funnet |= {r["linje"] for r in les_csv(DATA / "arkiv" / f"{d}.csv")}
        for d in dager_turer[-14:]:
            funnet |= {t["linje"] for t in les_turer(d)}
        LINJER = sorted(funnet, key=lambda x: (int(x) if x.isdigit() else 9999, x))
    LINJER = [l for l in LINJER if l not in UTELATTE_LINJER]
    for l in UTELATTE_LINJER:                              # rydd bort gamle filer for utelatte linjer
        (WEB / "avganger" / f"{l}.json").unlink(missing_ok=True)
    for p in (WEB / "avganger").glob("*.json"):           # og for linjer som ikke lenger har data (andre selskaper)
        if p.stem not in LINJER:
            p.unlink()
    navn = hent_linjenavn()
    endret += skriv(WEB / "linjer.json", {l: navn.get(l, "") for l in LINJER})
    # hvilket selskap hver linje tilhører: flertallet i loggen og arkivet de siste 14 dagene, ellers kjent fra før
    op_teller = defaultdict(Counter)
    med_kjoretoy = set()          # selskaper med logget kjøretøy (Vy Buss og Boreal har bare rutetider)
    for d in dager_turer[-14:]:
        for t in les_turer(d):
            op_teller[t["linje"]][selskap(t)] += 1
            med_kjoretoy.add(selskap(t))
    for d in dager_arkiv[-14:]:
        for r in les_csv(DATA / "arkiv" / f"{d}.csv"):
            op_teller[r["linje"]][r.get("operator") or "nobina"] += 1
    ops = OP.til_nettsiden()
    meta = OP.linje_meta()
    ops["linjer"] = {}
    for l in LINJER:
        o = op_teller[l].most_common(1)[0][0] if op_teller[l] else OP.fra_ref("", "OST", l)
        m = (meta.get(l) or {}).get("modus") or OP.SELSKAP.get(o, ("", "buss"))[1]
        ops["linjer"][l] = {"o": o, "n": navn.get(l, ""), "m": m}
    ops["med_kjoretoy"] = sorted(med_kjoretoy)
    endret += skriv(WEB / "operatorer.json", ops)
    idag_d = date.fromisoformat(i_dag)
    endret += skriv(WEB / "kalender.json", {"dager": kalender((idag_d - timedelta(days=14)).isoformat(),
                                                              (idag_d + timedelta(days=120)).isoformat())})

    # ---- arkiv: punktlighet per dag/linje + arkivtider per tur ----
    punkt, arkiv_tur = {}, {}
    for d in dager_arkiv:
        pr = defaultdict(lambda: [0, 0, 0, 0, 0, 0, 0])  # turer, innstilt, sum_avg, n_avg, sum_ank, n_ank, sent
        for r in les_csv(DATA / "arkiv" / f"{d}.csv"):
            if r["linje"] in UTELATTE_LINJER:
                continue
            p = pr[r["linje"]]
            p[0] += 1
            if r["innstilt"] == "1":
                p[1] += 1
            else:
                a, k = tall(r["avgang_forsinkelse"]), tall(r["ankomst_forsinkelse"])
                if a is not None:
                    p[2] += a; p[3] += 1
                if k is not None:
                    p[4] += k; p[5] += 1; p[6] += k > 180
            if r["linje"] in LINJER:
                arkiv_tur[r["journey_key"]] = {
                    "dato": d, "linje": r["linje"], "avgang": hhmm(r["avgang_plan"]),
                    "start": r["start"], "slutt": r["slutt"], "ank": tall(r["ankomst_forsinkelse"]),
                    "ank_plan": hhmm(r["ankomst_plan"]),
                    "maks": tall(r["maks_forsinkelse"]), "innstilt": r["innstilt"] == "1",
                    "op": r.get("operator") or "nobina"}
        punkt[d] = dict(pr)
    endret += skriv(WEB / "punkt.json", {"dager": punkt})

    # ---- turer per dag ----
    alle_turer = {}
    for d in sorted(set(dager_turer) | set(dager_arkiv) | set(dager_avvik)):
        turer = [t for t in les_turer(d) if t["linje"] in LINJER]
        # Avvik fra SIRI-ET (innstilte, delvis innstilte og ekstra turer), logget gjennom dagen
        avvik = avvik_dag(d, arkiv_tur)
        alle_turer[d] = turer
        ark = {k: v for k, v in arkiv_tur.items() if v["dato"] == d}
        rader = []
        for t in turer:
            a = ark.get(t["journey_key"], {})
            rader.append([kort(t["journey_key"]), t["buss_nr"], t["linje"], a.get("avgang") or t.get("avgang") or "",
                          t.get("fra") or "", t.get("til") or "", t["forste_sett"][:19], avgrens_sist(t),
                          tall(t["siste_forsinkelse"]), tall(t["maks_forsinkelse"]),
                          a.get("ank_plan") or t.get("ankomst") or ""])
        arkiv_kort = {kort(k): [v["linje"], v["avgang"], v["start"][:19], v["slutt"][:19], v["ank"], v["maks"],
                                int(v["innstilt"]), v.get("ank_plan") or ""] for k, v in ark.items()}
        if rader or arkiv_kort or avvik:
            endret += skriv(WEB / "dag" / f"{d}.json", {"dato": d, "turer": rader, "arkiv": arkiv_kort, "avvik": avvik})

    # ---- avganger: historikk, gjetninger og omløpskjeder (bare fullførte dager) ----
    def start_for(d, t):
        a = arkiv_tur.get(t["journey_key"])
        if a and a["start"]:
            return a["start"][:19]
        if t.get("avgang"):
            dd = datetime.fromisoformat(d) + (timedelta(days=1) if t["avgang"] < "04:00" else timedelta())
            return f"{dd:%Y-%m-%d}T{t['avgang']}:00"
        return t["forste_sett"][:19]

    def slutt_for(t):
        a = arkiv_tur.get(t["journey_key"])
        return (a["slutt"] if a and a["slutt"] else t["sist_sett"])[:19]

    info = defaultdict(lambda: {"avgang": "", "fra": "", "til": "", "linje": "", "ank": ""})
    hist = defaultdict(lambda: defaultdict(list))         # (dagtype, id) -> dato -> [buss]
    forg = defaultdict(Counter)                             # (dagtype, id) -> Counter(forgjenger-id)
    neste = defaultdict(Counter)                            # (dagtype, id) -> Counter(etterfølger-id)
    arkiv_dager = defaultdict(lambda: [0, 0, 0, 0])         # (dagtype, id) -> dager, innstilt, sum_ank, n_ank
    for k, a in arkiv_tur.items():
        if a["dato"] >= i_dag:
            continue
        base = k.split("|")[0]
        dt = dagtype(a["dato"])[0]
        x = arkiv_dager[(dt, base)]
        x[0] += 1; x[1] += a["innstilt"]
        if a["ank"] is not None:
            x[2] += a["ank"]; x[3] += 1
        i = info[base]
        i["avgang"] = i["avgang"] or a["avgang"]; i["linje"] = a["linje"]; i["ank"] = i["ank"] or a.get("ank_plan") or ""
    for d, turer in alle_turer.items():
        if d >= i_dag:
            continue
        dt = dagtype(d)[0]
        per_buss = defaultdict(list)
        for t in turer:
            if t["journey_key"].startswith("tidlig|"):
                continue
            base = t["journey_key"].split("|")[0]
            i = info[base]
            i["avgang"] = i["avgang"] or t.get("avgang") or ""
            i["fra"] = i["fra"] or t.get("fra") or ""
            i["til"] = i["til"] or t.get("til") or ""
            i["ank"] = i["ank"] or t.get("ankomst") or ""
            i["linje"] = t["linje"]
            hist[(dt, base)][d].append(t["buss_nr"])
            per_buss[t["buss_nr"]].append((start_for(d, t), slutt_for(t), base))
        for lst in per_buss.values():
            lst.sort()
            for (s1, e1, p), (s2, e2, y) in zip(lst, lst[1:]):
                try:
                    pause = (datetime.fromisoformat(s2) - datetime.fromisoformat(e1)).total_seconds() / 60
                except ValueError:
                    continue
                if -10 <= pause <= 90:
                    forg[(dt, y)][p] += 1
                    neste[(dt, p)][y] += 1

    for linje in LINJER:
        ut = {"linje": linje, **{dt: [] for dt in DAGTYPER}}
        nokler = {k for k in set(hist) | set(arkiv_dager) if info[k[1]]["linje"] == linje}
        for dt, base in nokler:
            h = hist.get((dt, base), {})
            busser = Counter(nr for lst in h.values() for nr in lst)
            typer = Counter()
            for nr, n in busser.items():
                typer[busstype(nr)] += n
            tot = sum(busser.values())
            ad = arkiv_dager.get((dt, base), [0, 0, 0, 0])
            sett = len(h)
            ut[dt].append({
                "id": kort(base), "avgang": info[base]["avgang"], "fra": info[base]["fra"], "til": info[base]["til"],
                "dager_sett": sett, "dager_arkiv": ad[0], "innstilt": ad[1],
                "snitt_min": round(ad[2] / ad[3] / 60, 1) if ad[3] else None,
                "typer": dict(typer),
                "busser": [[nr, n] for nr, n in busser.most_common(6)],
                "gjetning": [typer.most_common(1)[0][0], round(100 * typer.most_common(1)[0][1] / tot)] if tot else None,
                "forgjengere": [[kort(p), info[p]["linje"], info[p]["avgang"], n, round(100 * n / max(1, sett))]
                                for p, n in forg.get((dt, base), Counter()).most_common(3)],
                "historikk": [[d, lst] for d, lst in sorted(h.items(), reverse=True)[:30]],
            })
        for dt in DAGTYPER:
            ut[dt].sort(key=lambda x: (x["avgang"] or "99", x["id"]))
        endret += skriv(WEB / "avganger" / f"{linje}.json", ut)

    # ---- etterprøving av prognosen (én gang per dag) og omløp med valgt vekting ----
    ukedag = 1.0
    # omløp gir bare mening når kjøretøyet er det samme hele dagen – ikke for tognummer
    kjoretoy_turer = {d: [t for t in lst if not er_tog(selskap(t))] for d, lst in alle_turer.items()}
    try:
        treff = bygg_treff(kjoretoy_turer, arkiv_tur, i_dag, len(dager_arkiv))
        if treff:
            endret += skriv(WEB / "treff.json", treff)
            ukedag = treff.get("ukedag", {}).get("valgt", 1.0)
    except Exception as e:
        print(f"bygg.py: treff feilet: {e}")
    try:
        for dt, obj in bygg_omlop(kjoretoy_turer, arkiv_tur, i_dag, ukedag).items():
            endret += skriv(WEB / "omlop" / f"{dt}.json", obj)
        shutil.rmtree(WEB / "kjede", ignore_errors=True)    # erstattet av web/omlop/
    except Exception as e:
        print(f"bygg.py: omløp feilet: {e}")

    endret += skriv(WEB / "flate.json", bygg_flate(alle_turer, dager_turer, i_dag))
    for navn, lag in (("lading", lambda: bygg_lading(alle_turer, arkiv_tur, i_dag)),
                      ("idag", lambda: bygg_idag(alle_turer, arkiv_tur, dager_avvik, i_dag)),
                      ("vaer", lambda: bygg_vaer(arkiv_tur, alle_turer, i_dag)),
                      ("strekning", lambda: bygg_strekning(i_dag))):
        try:
            obj = lag()
            if obj:
                endret += skriv(WEB / f"{navn}.json", obj)
        except Exception as e:                       # en feil her skal ikke stoppe resten av nettsiden
            print(f"bygg.py: {navn} feilet: {e}")
    endret += skriv(WEB / "uke.json", bygg_uke(arkiv_tur, alle_turer, dager_avvik, i_dag))
    endret += skriv(WEB / "indeks.json", {
        "linjer": LINJER, "dager_turer": dager_turer, "dager_arkiv": dager_arkiv,
        # dager etter i dag (SIRI-ET melder innstillinger for i morgen) vises ikke i datovelgerne
        "dager": sorted(p.stem for p in (WEB / "dag").glob("*.json") if p.stem <= i_dag)})
    print(f"bygg.py: {endret} filer oppdatert")


if __name__ == "__main__":
    main()
