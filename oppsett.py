"""Felles innstillinger for loggeren og nettsiden."""

# Linjer som kjøres med innleide busser uten sporing hos Entur. De får aldri (eller nesten aldri) bussnummer
# i loggen, så de holdes utenfor linjelister, statistikk, prognoser og varsler.
# 197: 0 av 24 turer logget per dag. 172: 1–2 av 7 turer logget per dag.
UTELATTE_LINJER = {"197", "172"}
