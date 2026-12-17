#!/usr/bin/env bash
# Lagrer nye data og oppdaterer nettsiden (web/) i ÉN commit, så GitHub Pages bygges én gang per runde.
# Dagsfilene (data/ÅÅÅÅ-MM-DD.csv) flettes rad for rad med det som allerede ligger på GitHub,
# så to kjøringer som overlapper aldri gir konflikt eller tapte data.
set -u
MELDING="$1"
git config user.name "busslogger"
git config user.email "busslogger@users.noreply.github.com"

# Ta vare på våre endrede/nye datafiler før vi henter siste versjon
TMP=$(mktemp -d)
mapfile -t ENDRET < <( { git diff --name-only -- data; git ls-files --others --exclude-standard -- data; } | sort -u)
for f in "${ENDRET[@]}"; do mkdir -p "$TMP/$(dirname "$f")"; cp "$f" "$TMP/$f"; done
[ ${#ENDRET[@]} -eq 0 ] && echo "Ingen nye data – oppdaterer bare nettsiden"

for i in 1 2 3 4 5 6; do
  git fetch -q origin main && git reset -q --hard origin/main || { sleep $((i * 5)); continue; }
  # Dagsfiler i data/ flettes; andre filer (f.eks. data/arkiv/) kopieres som de er
  if ls "$TMP"/data/*.csv >/dev/null 2>&1; then python3 flett.py "$TMP/data" data; fi
  if ls "$TMP"/data/avvik/*.csv >/dev/null 2>&1; then python3 flett.py "$TMP/data/avvik" data/avvik journey_key; fi
  if [ -d "$TMP/data" ]; then
    ( cd "$TMP" && find data -mindepth 2 -type f -not -path 'data/avvik/*' ) | while read -r f; do mkdir -p "$(dirname "$f")"; cp "$TMP/$f" "$f"; done
  fi
  python3 rens.py || echo "::warning::rens.py feilet"   # sletter data om andre selskaper enn Nobina
  python3 vedlikehold.py || echo "::warning::vedlikehold.py feilet"
  python3 bygg.py || echo "::warning::bygg.py feilet – lagrer data uten å oppdatere nettsiden"
  cp index.html nobina.html   # Nobina-siden er alltid en kopi av hovedsiden
  git add data web nobina.html
  if git diff --cached --quiet; then echo "Ingenting nytt å lagre"; exit 0; fi
  git commit -q -m "$MELDING"
  if git push -q origin HEAD:main; then echo "Lagret"; exit 0; fi
  sleep $((i * 5))
done
echo "::error::Klarte ikke lagre data"
exit 1
