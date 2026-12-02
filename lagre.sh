#!/usr/bin/env bash
# Lagrer nye data og oppdaterte nettsidefiler (web/) til GitHub.
# Tåler at logg- og arkivjobben lagrer samtidig: datafilene kolliderer aldri, og
# nettsidefilene bygges bare på nytt fra siste versjon hvis det oppstår konflikt.
set -u
MELDING="$1"
git config user.name "busslogger"
git config user.email "busslogger@users.noreply.github.com"

git add data
if ! git diff --cached --quiet; then
  git commit -q -m "$MELDING"
  lagret=0
  for i in 1 2 3 4 5; do
    if git pull -q --rebase && git push -q; then lagret=1; break; fi
    git rebase --abort 2>/dev/null
    sleep $((i * 10))
  done
  [ "$lagret" = 1 ] || { echo "::error::Klarte ikke lagre data"; exit 1; }
else
  echo "Ingen nye data"
fi

for i in 1 2 3 4 5; do
  python3 bygg.py
  git add web
  if git diff --cached --quiet; then echo "Nettsiden er oppdatert"; exit 0; fi
  git commit -q -m "Oppdater nettsiden"
  if git pull -q --rebase && git push -q; then exit 0; fi
  git rebase --abort 2>/dev/null
  git reset -q --hard origin/main
  sleep $((i * 5))
done
echo "::error::Klarte ikke lagre nettsidefilene"
exit 1
