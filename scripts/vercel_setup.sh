#!/bin/bash
# One-time Vercel setup + first production deploy. Run from anywhere:  bash scripts/vercel_setup.sh
# It signs you in to Vercel (browser), creates the project, stores the secrets from data/config.json
# as Vercel environment variables (never printed, never uploaded as files), sets the site password and deploys.
set -e
cd "$(dirname "$0")/.."
V="npx --yes vercel@latest"
$V whoami >/dev/null 2>&1 || $V login
$V link --yes
val() { python3 -I -c "import json,sys;print(json.load(open('data/config.json')).get(sys.argv[1]) or '',end='')" "$1"; }
add() { printf %s "$2" | $V env add "$1" production --force >/dev/null && echo "set $1"; }
add GATEWAY_URL "$(val gateway_url)"
add GATEWAY_TOKEN "$(val token)"
G="$(val gemini_api_key)"; [ -n "$G" ] && add GEMINI_API_KEY "$G"
read -r -s -p "Choose a password for the site (asked when anyone opens it): " PW; echo
[ -n "$PW" ] || { echo "A password is required."; exit 1; }
add APP_PASSWORD "$PW"
$V --prod --yes
echo
echo "Deployed. Open the URL above, enter any user name and your password. The first load takes about a minute."
