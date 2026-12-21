#!/bin/sh
# Daily scrape on the Pi (systemd tower-jobs.timer, 8am): pull, scrape, push the results.
set -e
cd "$(dirname "$0")"
git pull -q --rebase
python3 scrape.py
git add data/jobs.json data/seen.json
git commit -q -m "jobs $(date +%F)" || true
git push -q
