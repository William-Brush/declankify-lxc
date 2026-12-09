#!/usr/bin/env bash
# Install or update the review page's server side for one client. Run on the LXC, as root. Safe to re-run.
#   bash /opt/declankify/install-review.sh example-realty --public-host review.example.com [--public-host other.name] [--publish <LAN ip>:8080]
#        [--access-team TEAM --access-aud AUD_TAG --access-email EMAIL [--access-email EMAIL2]]    (Cloudflare Access: people sign in there, not here)
# It: makes the folders and gives reviews/<client> to the page's uid (10003, never the agent's 10001); installs the systemd units
# (the runner's, and the one that fires when the client presses Send); records the client and host in .env (never prints it);
# builds the page's image. It starts the page only when the login is set up (a users file and signing key exist: web.py refuses to
# start without the key; `auth.py add` makes both, and `remove` may empty the list afterwards when Access is the only way in). It does NOT touch Tailscale or serve.json: the public route is its own step (README).
#   Add a user (a login is an EMAIL):   python3 -I /opt/declankify/review/auth.py --client example-realty add alex@example.com --generate --out /root/alex-login.txt
set -euo pipefail
APP="${APP_DIR:-/opt/declankify}"
DATA="${DATA_DIR:-/srv/declankify}"
REVIEW_UID=10003
SLUG="${1:-}"; shift || true
case "$SLUG" in ''|-*|*-|*[!a-z0-9-]*) echo "usage: $0 <client-slug> [--public-host NAME]... [--publish IP:8080] [--access-team T --access-aud TAG --access-email E]..." >&2; exit 2 ;; esac
HOST=""; PUBLISH=""; ACCESS_TEAM=""; ACCESS_AUD=""; ACCESS_EMAILS=""
while [ $# -gt 0 ]; do
  case "$1" in
    --public-host) HOST="${HOST:+$HOST,}${2:-}"; shift ;;          # repeatable: names are comma-joined
    --publish) PUBLISH="${2:-}"; shift ;;                        # <LAN ip>:8080, so a reverse proxy on another machine can reach the page
    --access-team) ACCESS_TEAM="${2:-}"; shift ;;                # Cloudflare Zero Trust team name (myteam = myteam.cloudflareaccess.com)
    --access-aud) ACCESS_AUD="${2:-}"; shift ;;                  # the Access application's AUD tag
    --access-email) ACCESS_EMAILS="${ACCESS_EMAILS:+$ACCESS_EMAILS,}${2:-}"; shift ;;   # repeatable
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
  shift
done
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
[ -f "$APP/review/web.py" ] || { echo "$APP/review/web.py is missing: unpack the installer first" >&2; exit 1; }

echo "==> folders"
mkdir -p "$DATA/reviews/$SLUG/outbox" "$APP/review-auth" "$APP/clients"
chown -R "$REVIEW_UID:$REVIEW_UID" "$DATA/reviews/$SLUG"
find "$DATA/reviews/$SLUG" -type d -exec chmod 0755 {} +
find "$DATA/reviews/$SLUG" -type f -exec chmod 0644 {} +
chown root:"$REVIEW_UID" "$APP/review-auth"
chmod 0750 "$APP/review-auth"          # auth.py writes the users file and key here, owned by the page's uid, mode 0600

echo "==> systemd units"
cp -f "$APP"/runner/systemd/declankify-runner@.service "$APP"/runner/systemd/declankify-runner@.path \
      "$APP"/runner/systemd/declankify-runner@.timer "$APP"/runner/systemd/declankify-send@.path /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now "declankify-runner@$SLUG.path" "declankify-runner@$SLUG.timer" "declankify-send@$SLUG.path" >/dev/null
systemctl is-active "declankify-runner@$SLUG.path" "declankify-runner@$SLUG.timer" "declankify-send@$SLUG.path"

echo "==> .env (only the review lines; values are not secrets)"
touch "$APP/.env"; chmod 0600 "$APP/.env"
setenv() {  # setenv KEY VALUE: add the line if the key is absent; if present and a value was given, replace it
  if grep -q "^$1=" "$APP/.env"; then
    if [ -n "$2" ]; then sed -i "s|^$1=.*|$1=$2|" "$APP/.env"; fi    # (an `&&` here made an empty value end the whole script under set -e)
  else
    printf '%s=%s\n' "$1" "$2" >> "$APP/.env"
  fi
}
setenv REVIEW_CLIENT "$SLUG"
setenv REVIEW_PUBLIC_HOSTS "$HOST"
setenv REVIEW_COOKIE_SECURE "1"
setenv REVIEW_PUBLISH "$PUBLISH"
setenv REVIEW_ACCESS_TEAM "$ACCESS_TEAM"
setenv REVIEW_ACCESS_AUD "$ACCESS_AUD"
setenv REVIEW_ACCESS_EMAILS "$ACCESS_EMAILS"
echo "REVIEW_CLIENT / _PUBLIC_HOSTS / _COOKIE_SECURE / _PUBLISH / _ACCESS_TEAM / _ACCESS_AUD / _ACCESS_EMAILS are set"
# Access is all or nothing: half a setting would stop the page from starting (web.py says which part is missing).
n=0; for v in "$(grep '^REVIEW_ACCESS_TEAM=' "$APP/.env" | cut -d= -f2-)" "$(grep '^REVIEW_ACCESS_AUD=' "$APP/.env" | cut -d= -f2-)" "$(grep '^REVIEW_ACCESS_EMAILS=' "$APP/.env" | cut -d= -f2-)"; do [ -n "$v" ] && n=$((n+1)); done
[ "$n" = 0 ] || [ "$n" = 3 ] || { echo "Cloudflare Access needs all of --access-team, --access-aud and --access-email (or none): only $n of 3 are set in .env" >&2; exit 2; }

echo "==> image"
cd "$APP"
docker compose build review 2>&1 | tail -3

if [ -f "$APP/review-auth/session.key" ] && [ -f "$APP/review-auth/$SLUG.users.json" ]; then
  echo "==> start the page"
  docker compose up -d review 2>&1 | tail -2
  sleep 6
  docker compose ps review
else
  echo "==> not started: no user yet. Add one, then re-run this script:"
  echo "    python3 -I $APP/review/auth.py --client $SLUG add EMAIL --generate --out /root/login.txt"
fi
