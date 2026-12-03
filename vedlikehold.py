#!/usr/bin/env python3
"""
Holder datamengden i sjakk, så systemet kan gå i årevis uten tilsyn. Kjøres av lagre.sh før bygg.py.

1. Pakker dagsfiler eldre enn PAKK_DAGER dager til én gzip-fil per måned
   (data/pakket/<mappe>/ÅÅÅÅ-MM.csv.gz). Ingenting slettes uten at det først er pakket.
2. Sletter varselstatus (data/varsler/) eldre enn 14 dager – den brukes bare til å unngå doble varsler.
3. Måler størrelsen på repoet (GitHub API), data/ og web/ én gang i timen, og fører en dagslogg i
   data/meta/storrelse.csv. Ut fra veksten beregnes hvor lenge det er til GitHubs anbefalte grense.
4. Skriver web/drift.json til siden «Drift», og sender varsel (ntfy, emnet «drift» og «alle»)
   når repoet nærmer seg grensen.
Kun Python standardbibliotek.
"""
import csv
import gzip
import io
import json
import os
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

ROT = Path(__file__).resolve().parent
DATA, WEB, META = ROT / "data", ROT / "web", ROT / "data" / "meta"
PAKK_DAGER = 180
GRENSE_MB = 1000          # GitHub anbefaler under 1 GB per repo, og Pages-nettsteder kan være maks 1 GB
ADVARSEL_MB, KRITISK_MB = 700, 900
STR_FIL = META / "storrelse.csv"
S_FELT = ["dato", "tid", "repo_kb", "data_kb", "web_kb", "filer"]
MAPPER = {"": "logg", "arkiv": "arkiv", "strekning": "strekning", "avvik": "avvik", "ekstra": "ekstra"}


def mappe_kb(sti):
    tot, n = 0, 0
    for p in sti.rglob("*"):
        if p.is_file():
            tot += p.stat().st_size
            n += 1
    return round(tot / 1024), n


def repo_kb():
    repo = os.environ.get("GITHUB_REPOSITORY", "ulrikboyn/busslogg")
    hode = {"Accept": "application/vnd.github+json", "User-Agent": "busslogg"}
    if os.environ.get("GH_TOKEN"):
        hode["Authorization"] = "Bearer " + os.environ["GH_TOKEN"]
    try:
        with urllib.request.urlopen(urllib.request.Request(f"https://api.github.com/repos/{repo}", headers=hode), timeout=20) as r:
            return int(json.loads(r.read())["size"])
    except Exception as e:
        print("vedlikehold: fikk ikke repostørrelse:", e)
        return None


def les_storrelse():
    if not STR_FIL.exists():
        return []
    with STR_FIL.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def oppdater_storrelse():
    rader = les_storrelse()
    na = datetime.now()
    if rader and rader[-1]["dato"] == na.strftime("%Y-%m-%d"):
        try:
            if na - datetime.fromisoformat(f"{rader[-1]['dato']}T{rader[-1]['tid']}") < timedelta(hours=1):
                return rader
        except ValueError:
            pass
        rader = rader[:-1]                         # én rad per dag – den siste målingen gjelder
    d_kb, d_n = mappe_kb(DATA)
    w_kb, w_n = mappe_kb(WEB)
    r_kb = repo_kb()
    if r_kb is None and rader:
        r_kb = rader[-1]["repo_kb"]
    rader.append({"dato": na.strftime("%Y-%m-%d"), "tid": na.strftime("%H:%M"), "repo_kb": r_kb or "",
                  "data_kb": d_kb, "web_kb": w_kb, "filer": d_n + w_n})
    META.mkdir(parents=True, exist_ok=True)
    with STR_FIL.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=S_FELT)
        w.writeheader()
        w.writerows(rader)
    return rader


def husk_sist_sett(filer):
    """Før bussloggen pakkes: husk første/siste gang hver buss ble sett, så Flåten fortsatt vet det."""
    sti = META / "sist_sett.json"
    try:
        kjent = json.loads(sti.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        kjent = {}
    for p in filer:
        with p.open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                nr = r.get("buss_nr")
                if not nr:
                    continue
                forste, sist = r["forste_sett"][:19], r["sist_sett"][:19]
                x = kjent.get(nr)
                if not x:
                    kjent[nr] = [forste, sist, r.get("linje", "")]
                else:
                    x[0] = min(x[0], forste)
                    if sist > x[1]:
                        x[1], x[2] = sist, r.get("linje", "")
    sti.write_text(json.dumps(kjent, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def pakk(i_dag):
    grense = (i_dag - timedelta(days=PAKK_DAGER)).isoformat()
    pakket = 0
    alle_logg = sorted(p.stem for p in DATA.glob("????-??-??.csv"))
    if alle_logg and not (META / "forste_dag.txt").exists():
        META.mkdir(parents=True, exist_ok=True)
        (META / "forste_dag.txt").write_text(alle_logg[0] + "\n")
    for under, navn in MAPPER.items():
        kilde = DATA / under if under else DATA
        gamle = sorted(p for p in kilde.glob("????-??-??.csv") if p.stem < grense)
        if not gamle:
            continue
        if navn == "logg":
            husk_sist_sett(gamle)
        per_mnd = {}
        for p in gamle:
            per_mnd.setdefault(p.stem[:7], []).append(p)
        ut = DATA / "pakket" / navn
        ut.mkdir(parents=True, exist_ok=True)
        for mnd, filer in per_mnd.items():
            mal = ut / f"{mnd}.csv.gz"
            # eksisterende innhold i månedsfilen beholdes; nye dager legges til (samme kolonner + 'fil')
            rader, felt = [], ["fil"]
            if mal.exists():
                with gzip.open(mal, "rt", encoding="utf-8") as f:
                    les = csv.DictReader(f)
                    felt = list(les.fieldnames or ["fil"])
                    rader = list(les)
            ferdig = {r["fil"] for r in rader}
            for p in filer:
                if p.stem in ferdig:
                    continue
                with p.open(encoding="utf-8") as f:
                    les = csv.DictReader(f)
                    for k in les.fieldnames or []:
                        if k not in felt:
                            felt.append(k)
                    for r in les:
                        r["fil"] = p.stem
                        rader.append(r)
            buf = io.StringIO()
            w = csv.DictWriter(buf, fieldnames=felt, extrasaction="ignore")
            w.writeheader()
            w.writerows(rader)
            tmp = mal.with_suffix(".tmp")
            with gzip.open(tmp, "wt", encoding="utf-8") as f:
                f.write(buf.getvalue())
            # kontroll: les tilbake før originalene slettes
            with gzip.open(tmp, "rt", encoding="utf-8") as f:
                tilbake = {r["fil"] for r in csv.DictReader(f)}
            if all(p.stem in tilbake or p.stat().st_size < 200 for p in filer):
                tmp.replace(mal)
                for p in filer:
                    p.unlink()
                    pakket += 1
            else:
                tmp.unlink()
                print(f"vedlikehold: kontroll av {mal} feilet – lar dagsfilene ligge")
    # gammel varselstatus
    for p in (DATA / "varsler").glob("????-??-??.json"):
        if p.stem < (i_dag - timedelta(days=14)).isoformat():
            p.unlink()
    return pakket


def main():
    i_dag = date.today()
    pakket = pakk(i_dag)
    rader = oppdater_storrelse()
    siste = rader[-1]
    repo_mb = round(float(siste["repo_kb"]) / 1024, 1) if siste.get("repo_kb") else None
    web_mb = round(float(siste["web_kb"]) / 1024, 1)
    data_mb = round(float(siste["data_kb"]) / 1024, 1)
    vekst = None
    med = [r for r in rader if r.get("repo_kb")]
    if len(med) >= 2:
        a, b = med[max(0, len(med) - 8)], med[-1]
        dager = (date.fromisoformat(b["dato"]) - date.fromisoformat(a["dato"])).days
        if dager >= 1:
            vekst = round((float(b["repo_kb"]) - float(a["repo_kb"])) / 1024 / dager, 2)
    storst = max(x for x in (repo_mb, web_mb) if x is not None)
    status = "kritisk" if storst >= KRITISK_MB else "advarsel" if storst >= ADVARSEL_MB else "ok"
    igjen = round((GRENSE_MB - storst) / vekst) if vekst and vekst > 0 else None
    logg = sorted(p.stem for p in DATA.glob("????-??-??.csv"))
    arkiv = sorted(p.stem for p in (DATA / "arkiv").glob("????-??-??.csv"))
    vaer = sorted((DATA / "vaer").glob("????-??.csv"))
    siste_vaer = ""
    if vaer:
        with vaer[-1].open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                siste_vaer = r["tid"]
    try:
        forste = (META / "forste_dag.txt").read_text().strip()
    except OSError:
        forste = logg[0] if logg else ""
    pakket_mnd = sorted({p.stem.split(".")[0] for p in (DATA / "pakket").rglob("*.csv.gz")})
    drift = {
        "oppdatert": datetime.now().isoformat(timespec="seconds"), "status": status,
        "repo_mb": repo_mb, "data_mb": data_mb, "web_mb": web_mb, "filer": int(siste["filer"]),
        "vekst_mb_dag": vekst, "dager_til_grense": igjen, "grense_mb": GRENSE_MB,
        "forste_dag": forste, "dager_logget": len(logg), "siste_arkiv": arkiv[-1] if arkiv else "",
        "siste_vaer": siste_vaer, "pakket": pakket_mnd, "pakk_dager": PAKK_DAGER,
        "historikk": [[r["dato"], float(r["repo_kb"]) if r.get("repo_kb") else None, float(r["data_kb"]), float(r["web_kb"])]
                      for r in rader[-60:]],
    }
    WEB.mkdir(exist_ok=True)
    tekst = json.dumps(drift, ensure_ascii=False, separators=(",", ":"))
    (WEB / "drift.json").write_text(tekst, encoding="utf-8")
    if status == "kritisk" or (status == "advarsel" and i_dag.weekday() == 0):   # advarsel bare på mandager
        try:
            import varsler
            uke = i_dag.strftime("%G-W%V")
            varsler.varsle(f"drift|{status}|{uke}", ["drift", "alle"],
                           "Busslogg: repoet nærmer seg grensen" if status == "advarsel" else "Busslogg: repoet er nesten fullt",
                           f"Repoet er {storst:.0f} MB av anbefalte {GRENSE_MB} MB"
                           + (f", og vokser {vekst:.1f} MB per dag" if vekst else "")
                           + ". Kjør «Komprimer historikk» under Actions på GitHub.",
                           varsler.SIDE + "#drift", "warning", i_dag.isoformat())
            varsler.lagre()
        except Exception as e:
            print("vedlikehold: varsel feilet:", e)
    print(f"vedlikehold: {pakket} dagsfiler pakket · repo {repo_mb} MB · data {data_mb} MB · web {web_mb} MB · status {status}")


if __name__ == "__main__":
    main()
