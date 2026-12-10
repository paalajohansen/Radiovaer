#!/bin/sh
# Timesjobben på serveren (se backend/radiovaer/serverjobb.py). Publiseringen legger denne fila
# og Python-koden i <nettmappe>/_jobb/, som er stengt for nettlesere med .htaccess. Fra cron:
#
#   7 * * * * sh $HOME/www/radiovaer/_jobb/timesjobb.sh >> $HOME/radiovaer-timesjobb.log 2>&1
#
# Krever python3 (3.8 eller nyere) med httpx: python3 -m pip install --user httpx
# Bare én kjøring om gangen (flock), og med lav prioritet (nice), siden serveren deles med andre sider.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
SITE=$(dirname "$HERE")
export SITE_URL="${SITE_URL:-https://johansenutvikling.no/radiovaer}"
export PYTHONPATH="$HERE" PYTHONDONTWRITEBYTECODE=1
# Serveren har et minnetak per bruker; glibc gir ellers hver tråd sitt eget minneområde (64 MB).
export MALLOC_ARENA_MAX=2
cd "$HERE" || exit 1
exec flock -n "${TMPDIR:-/tmp}/radiovaer-timesjobb-$(id -u).lock" nice -n 10 python3 -m radiovaer.serverjobb "$SITE"
