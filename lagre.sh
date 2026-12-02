#!/usr/bin/env bash
# Lagrer nye data og oppdaterte nettsidefiler (web/) til GitHub.
# Dagsfilene (data/ÅÅÅÅ-MM-DD.csv) flettes rad for rad med det som allerede ligger
# på GitHub, så to kjøringer som overlapper aldri gir konflikt eller tapte data.
set -u
MELDING="$1"
git config user.name "busslogger"
git config user.email "busslogger@users.noreply.github.com"

# Ta vare på våre endrede/nye datafiler før vi henter siste versjon
TMP=$(mktemp -d)
mapfile -t ENDRET < <( { git diff --name-only -- data; git ls-files --others --exclude-standard -- data; } | sort -u)
if [ ${#ENDRET[@]} -eq 0 ]; then
  echo "Ingen nye data"
else
  for f in "${ENDRET[@]}"; do mkdir -p "$TMP/$(dirname "$f")"; cp "$f" "$TMP/$f"; done
  lagret=0
  for i in 1 2 3 4 5 6; do
    git fetch -q origin main && git reset -q --hard origin/main || { sleep $((i * 5)); continue; }
    # Dagsfiler i data/ flettes; andre filer (f.eks. data/arkiv/) kopieres som de er
    if ls "$TMP"/data/*.csv >/dev/null 2>&1; then python3 flett.py "$TMP/data" data; fi
    if [ -d "$TMP/data" ]; then
      ( cd "$TMP" && find data -mindepth 2 -type f ) | while read -r f; do mkdir -p "$(dirname "$f")"; cp "$TMP/$f" "$f"; done
    fi
    git add data
    if git diff --cached --quiet; then lagret=1; echo "Ingenting nytt etter fletting"; break; fi
    git commit -q -m "$MELDING"
    if git push -q origin HEAD:main; then lagret=1; break; fi
    sleep $((i * 5))
  done
  [ "$lagret" = 1 ] || { echo "::error::Klarte ikke lagre data"; exit 1; }
fi

for i in 1 2 3 4 5; do
  git fetch -q origin main && git reset -q --hard origin/main
  python3 bygg.py
  git add web
  if git diff --cached --quiet; then echo "Nettsiden er oppdatert"; exit 0; fi
  git commit -q -m "Oppdater nettsiden"
  if git push -q origin HEAD:main; then exit 0; fi
  sleep $((i * 5))
done
echo "::error::Klarte ikke lagre nettsidefilene"
exit 1
