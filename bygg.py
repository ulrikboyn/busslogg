#!/usr/bin/env python3
"""
Lager datafilene nettsiden (index.html) bruker, ut fra loggen og Enturs arkiv:

  web/indeks.json          hvilke dager som finnes, linjer, sist oppdatert
  web/punkt.json           punktlighet per dag og linje (alle Nobina-linjer)
  web/dag/ÅÅÅÅ-MM-DD.json  turer med bussnummer + arkivtider for linjene vi følger
  web/avganger/LINJE.json  historikk og gjetninger per avgang, delt på hverdag/lørdag/søndag,
                           med hvilke turer bussen vanligvis kjørte rett før (omløp)

Kjøres av GitHub Actions etter hver logging og hver arkivhenting. Kun standardbibliotek.
Skriver bare filer som faktisk har endret seg.
"""
import csv
import json
import os
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

ROT = Path(__file__).resolve().parent
DATA, WEB = ROT / "data", ROT / "web"
LINJER = os.environ.get("LINJER", "alle").split(",")   # "alle" = alle Nobina-linjer i dataene
DAGTYPE = {0: "hverdag", 1: "hverdag", 2: "hverdag", 3: "hverdag", 4: "hverdag", 5: "lordag", 6: "sondag"}


def busstype(nr):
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
        return {l["publicCode"]: l["lineName"] for l in linjer
                if l.get("publicCode") and (l.get("lineRef") or "").startswith("OST:Line:1_")}
    except Exception as e:
        print("Klarte ikke hente linjenavn:", e)
        return json.loads(sti.read_text(encoding="utf-8")) if sti.exists() else {}


# ---- Flåten (busphoto.eu, Nobina Nedre Glomma, levert 2023) ----
FLATE = list(range(1538, 1602)) + list(range(1602, 1621)) + list(range(1651, 1716))
TYPENAVN = {"rod-kort": "Rød kort", "rod-lang": "Rød lang", "gronn-kort": "Grønn kort",
            "gronn-lang": "Grønn lang", "innleid": "Innleid/lånt", "ukjent": "Ukjent"}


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
    nr_liste = [str(n) for n in FLATE] + sorted(n for n in info if not (n.isdigit() and int(n) in FLATE))
    busser = []
    for nr in nr_liste:
        x = info.get(nr)
        busser.append([nr, busstype(nr), x["sist"] if x else "", x["forste"] if x else "", x["turer"] if x else 0,
                       len(x["dager"]) if x else 0, x["linje"] if x else ""])
    return {"logget_fra": dager_turer[0] if dager_turer else "", "i_flaten": len(FLATE), "busser": busser}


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
                                "bussdager": set(), "innstilt_id": set()})
    for k, a in arkiv_tur.items():
        if a["dato"] >= i_dag:
            continue
        u = uker[date.fromisoformat(a["dato"]).strftime("%G-W%V")]
        u["dager"].add(a["dato"])
        u["turer"] += 1
        li = u["linjer"][a["linje"]]
        li[0] += 1
        if a["innstilt"]:
            u["innstilt"] += 1; li[1] += 1; u["innstilt_id"].add(kort(k))
            continue
        if a["ank"] is not None:
            u["sum"] += a["ank"]; u["n"] += 1; u["sent"] += a["ank"] > 180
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
        for r in les_csv(DATA / "avvik" / f"{d}.csv"):
            if r.get("type") == "innstilt" and kort(r["journey_key"]) not in u["innstilt_id"] and r.get("linje") in LINJER:
                u["innstilt"] += 1; u["linjer"][r["linje"]][1] += 1
    for d, turer in alle_turer.items():
        if d >= i_dag:
            continue
        u = uker[date.fromisoformat(d).strftime("%G-W%V")]
        if turer:
            u["bussdager"].add(d)
        for t in turer:
            u["busser"][t["buss_nr"]] += 1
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
                   "busser": [[nr, n] for nr, n in u["busser"].most_common(10)],
                   "ant_busser": len(u["busser"])})
    return {"uker": ut}


def main():
    global LINJER
    dager_turer = sorted(p.stem for p in DATA.glob("????-??-??.csv"))
    dager_turer = sorted(set(dager_turer) | {p.stem for p in (DATA / "ekstra").glob("????-??-??.csv")})
    dager_arkiv = sorted(p.stem for p in (DATA / "arkiv").glob("????-??-??.csv"))
    dager_avvik = sorted(p.stem for p in (DATA / "avvik").glob("????-??-??.csv"))
    i_dag = datetime.now().strftime("%Y-%m-%d")
    endret = 0
    if LINJER == ["alle"]:
        funnet = set()
        for d in dager_arkiv[-14:]:
            funnet |= {r["linje"] for r in les_csv(DATA / "arkiv" / f"{d}.csv")}
        for d in dager_turer[-14:]:
            funnet |= {t["linje"] for t in les_turer(d)}
        LINJER = sorted(funnet, key=lambda x: (int(x) if x.isdigit() else 9999, x))
    navn = hent_linjenavn()
    endret += skriv(WEB / "linjer.json", {l: navn.get(l, "") for l in LINJER})

    # ---- arkiv: punktlighet per dag/linje + arkivtider per tur ----
    punkt, arkiv_tur = {}, {}
    for d in dager_arkiv:
        pr = defaultdict(lambda: [0, 0, 0, 0, 0, 0, 0])  # turer, innstilt, sum_avg, n_avg, sum_ank, n_ank, sent
        for r in les_csv(DATA / "arkiv" / f"{d}.csv"):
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
                    "maks": tall(r["maks_forsinkelse"]), "innstilt": r["innstilt"] == "1"}
        punkt[d] = dict(pr)
    endret += skriv(WEB / "punkt.json", {"dager": punkt})

    # ---- turer per dag ----
    alle_turer = {}
    for d in sorted(set(dager_turer) | set(dager_arkiv) | set(dager_avvik)):
        turer = [t for t in les_turer(d) if t["linje"] in LINJER]
        # Avvik fra SIRI-ET (innstilte, delvis innstilte og ekstra turer), logget gjennom dagen
        avvik = [[kort(a["journey_key"]), a["linje"], a["avgang"], a.get("fra") or "", a.get("til") or "",
                  a["type"], tall(a.get("stopp_innstilt")), tall(a.get("stopp_totalt")),
                  a.get("registrert") or "", a.get("ankomst") or ""]
                 for a in (les_csv(DATA / "avvik" / f"{d}.csv") if d in dager_avvik else [])
                 if a.get("type") in ("innstilt", "delvis", "ekstra")]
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

    info = defaultdict(lambda: {"avgang": "", "fra": "", "til": "", "linje": ""})
    hist = defaultdict(lambda: defaultdict(list))         # (dagtype, id) -> dato -> [buss]
    forg = defaultdict(Counter)                             # (dagtype, id) -> Counter(forgjenger-id)
    arkiv_dager = defaultdict(lambda: [0, 0, 0, 0])         # (dagtype, id) -> dager, innstilt, sum_ank, n_ank
    for k, a in arkiv_tur.items():
        if a["dato"] >= i_dag:
            continue
        base = k.split("|")[0]
        dt = DAGTYPE[date.fromisoformat(a["dato"]).weekday()]
        x = arkiv_dager[(dt, base)]
        x[0] += 1; x[1] += a["innstilt"]
        if a["ank"] is not None:
            x[2] += a["ank"]; x[3] += 1
        i = info[base]
        i["avgang"] = i["avgang"] or a["avgang"]; i["linje"] = a["linje"]
    for d, turer in alle_turer.items():
        if d >= i_dag:
            continue
        dt = DAGTYPE[date.fromisoformat(d).weekday()]
        per_buss = defaultdict(list)
        for t in turer:
            if t["journey_key"].startswith("tidlig|"):
                continue
            base = t["journey_key"].split("|")[0]
            i = info[base]
            i["avgang"] = i["avgang"] or t.get("avgang") or ""
            i["fra"] = i["fra"] or t.get("fra") or ""
            i["til"] = i["til"] or t.get("til") or ""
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

    for linje in LINJER:
        ut = {"linje": linje, "hverdag": [], "lordag": [], "sondag": []}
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
        for dt in ("hverdag", "lordag", "sondag"):
            ut[dt].sort(key=lambda x: (x["avgang"] or "99", x["id"]))
        endret += skriv(WEB / "avganger" / f"{linje}.json", ut)

    endret += skriv(WEB / "flate.json", bygg_flate(alle_turer, dager_turer, i_dag))
    endret += skriv(WEB / "uke.json", bygg_uke(arkiv_tur, alle_turer, dager_avvik, i_dag))
    endret += skriv(WEB / "indeks.json", {
        "linjer": LINJER, "dager_turer": dager_turer, "dager_arkiv": dager_arkiv,
        "dager": sorted(p.stem for p in (WEB / "dag").glob("*.json"))})
    print(f"bygg.py: {endret} filer oppdatert")


if __name__ == "__main__":
    main()
