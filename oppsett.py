"""Felles innstillinger for loggeren og nettsiden."""

# Linjer som kjøres med innleide busser uten sporing hos Entur. De får aldri (eller nesten aldri) bussnummer
# i loggen, så de holdes utenfor linjelister, statistikk, prognoser og varsler.
# 197: 0 av 24 turer logget per dag. 172: 1–2 av 7 turer logget per dag.
UTELATTE_LINJER = {"197", "172"}

# Skoleferier i Østfold 2026–27 (videregående skoler i Østfold fylkeskommune og grunnskolene i området).
# Hverdager i disse periodene får egen dagtype, «ferie», fordi bussene da kjører uten skoleturer og med andre
# omløp. Første og siste dato er med. Legg inn neste skoleår her når skoleruta er klar.
SKOLEFERIER = [
    ("2026-12-21", "2027-01-01", "Juleferie"),     # siste skoledag 18. desember, første skoledag 4. januar
    ("2027-02-22", "2027-02-26", "Vinterferie"),
    ("2027-03-22", "2027-03-29", "Påskeferie"),
    ("2027-06-21", "2027-08-13", "Sommerferie"),   # skolestart antatt mandag 16. august 2027
]

# Dager med egne ruter (MM-DD): julaften og nyttårsaften kjøres med lørdagsruter.
# Helligdager (påske, pinse, 17. mai osv.) regnes ut i kalender.py og kjøres med søndagsruter.
SPESIALDAGER = {"12-24": ("lordag", "Julaften"), "12-31": ("lordag", "Nyttårsaften")}
