#!/bin/bash
# Installs or updates Video Report on an Ubuntu or Debian server. Safe to run again.
#   sudo ./install.sh report.example.com   with your own domain (point its DNS to this server first)
#   sudo ./install.sh                      without a domain: uses <server ip>.sslip.io
#   sudo ./install.sh login                log in to Claude again
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

NAME=video-report
ROOT=/opt/$NAME
SETTINGS=/etc/$NAME.env
APP_PATH="$ROOT/venv/bin:$ROOT/.local/bin:/usr/local/bin:/usr/bin:/bin"
CLAUDE="$ROOT/.local/bin/claude"
step() { printf '\n== %s\n' "$*"; }
die() { printf '\n%s\n' "$*" >&2; exit 1; }
setting() { sed -n "s/^$1=//p" "$SETTINGS" 2>/dev/null | tail -1; }
as_app() { (cd "$ROOT" && runuser -u "$NAME" -- env -i HOME="$ROOT" PATH="$APP_PATH" LANG=C.UTF-8 TERM="${TERM:-dumb}" \
  ${HTTPS_PROXY:+HTTPS_PROXY="$HTTPS_PROXY"} "$@"); }
logged_in() { [[ "$(as_app "$CLAUDE" auth status 2>/dev/null)" =~ \"loggedIn\":\ *true ]]; }

[ "$(id -u)" = 0 ] || die "Run it with sudo."
command -v apt-get >/dev/null || die "This installer knows Ubuntu and Debian only."

if [ "${1:-}" = login ]; then
  as_app "$CLAUDE" auth login --claudeai
  logged_in && echo "Logged in." && exit 0
  die "Still not logged in."
fi

memory=$(awk '/MemTotal|SwapTotal/ {s += $2} END {print int(s / 1024)}' /proc/meminfo)
mkdir -p "$ROOT"
[ "$(df -Pm "$ROOT" | awk 'NR == 2 {print $4}')" -gt 6000 ] || die "At least 6 GB of free disk space is needed."
[ "$memory" -gt 3500 ] || echo "Warning: only $memory MB of memory and swap. Whisper and Claude together need about 4 GB."

step "System packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q >/dev/null
apt-get install -y -q ffmpeg curl ca-certificates iproute2 python3 >/dev/null
id "$NAME" >/dev/null 2>&1 || useradd --system --user-group --home-dir "$ROOT" --shell /usr/sbin/nologin "$NAME"

step "Python packages"   # uv downloads a newer Python if the system one is too old for yt-dlp
UV="$(command -v uv || echo "$ROOT/bin/uv")"
[ -x "$UV" ] || curl -LsSf https://astral.sh/uv/install.sh | env UV_UNMANAGED_INSTALL="$ROOT/bin" sh
export UV_PYTHON_INSTALL_DIR="$ROOT/python" UV_LINK_MODE=copy
[ -x "$ROOT/venv/bin/python" ] || "$UV" venv -q --seed --clear --python ">=3.11" "$ROOT/venv"
"$UV" pip install -q -U --python "$ROOT/venv/bin/python" -r requirements.txt
rm -rf "$ROOT/app"
cp -R app "$ROOT/app"
chown -R "$NAME:$NAME" "$ROOT"
chmod 750 "$ROOT"

step "Claude Code"
[ -x "$CLAUDE" ] || as_app bash -c 'curl -fsSL https://claude.ai/install.sh | bash'
help="$(as_app "$CLAUDE" --help)"
for flag in --tools --json-schema --setting-sources --strict-mcp-config --no-session-persistence --disable-slash-commands --effort --system-prompt; do
  case "$help" in *"$flag"*) ;; *) die "This Claude Code has no $flag. Update it and start again." ;; esac
done
if logged_in; then
  echo "Logged in."
elif [ -t 0 ]; then
  echo "Log in with your Claude subscription: open the link on any device and paste the code here."
  as_app "$CLAUDE" auth login --claudeai || true
else
  echo "Not logged in yet. Run: sudo ./install.sh login"
fi

step "Whisper model (1.6 GB, only the first time)"
as_app "$ROOT/venv/bin/python" -c '
import os, sys
from faster_whisper import download_model
name = sys.argv[1] or "large-v3-turbo"
print(name if os.path.isdir(name) else download_model(name))' "$(setting WHISPER_MODEL)"

step "Service"
port="$(setting PORT)"
if [ -z "$port" ]; then
  for port in $(seq 8765 8799); do [ -n "$(ss -ltnH "sport = :$port")" ] || break; done
fi
password="$(setting APP_PASSWORD)"
[ -n "$password" ] || password="$("$ROOT/venv/bin/python" -c 'import secrets; print(secrets.token_urlsafe(15))')"
domain="${1:-$(setting DOMAIN)}"
if [ -z "$domain" ]; then
  ip="$(curl -4fsS --max-time 10 https://api.ipify.org || hostname -I | awk '{print $1}')"
  domain="${ip//./-}.sslip.io"
fi
[[ "$domain" =~ ^[A-Za-z0-9.-]+$ ]] || die "This is not a domain name: $domain"
umask 077
{
  echo "APP_PASSWORD=$password"
  echo "PORT=$port"
  echo "DOMAIN=$domain"
  echo "REPORT_MODEL=$(setting REPORT_MODEL | grep . || echo sonnet)"
  echo "WHISPER_MODEL=$(setting WHISPER_MODEL)"
} > "$SETTINGS.new"
mv "$SETTINGS.new" "$SETTINGS"
umask 022
cat > /etc/systemd/system/$NAME.service <<UNIT
[Unit]
Description=Video Report
After=network-online.target
Wants=network-online.target

[Service]
User=$NAME
WorkingDirectory=$ROOT
EnvironmentFile=$SETTINGS
Environment=HOME=$ROOT VIDEO_REPORT_HOME=$ROOT CLAUDE_BIN=$CLAUDE PYTHONUNBUFFERED=1 LANG=C.UTF-8
Environment=PATH=$APP_PATH
ExecStart=$ROOT/venv/bin/python -m app
Restart=always
RestartSec=5
TimeoutStopSec=20
Nice=10
NoNewPrivileges=yes
PrivateTmp=yes
ProtectHome=yes
ProtectSystem=strict
ReadWritePaths=$ROOT

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable -q "$NAME"
systemctl restart "$NAME"
for _ in $(seq 60); do curl -fs -o /dev/null "http://127.0.0.1:$port/" && break; sleep 1; done
curl -fs -o /dev/null "http://127.0.0.1:$port/" || die "The service did not start. Look at: journalctl -u $NAME -n 50"

step "HTTPS"
other="$(ss -ltnpH '( sport = :80 or sport = :443 )' | grep -v '"caddy"' || true)"
if [ -n "$other" ]; then
  cat <<NOTE
Another web server already uses port 80 or 443, so I did not touch it. Add this site to it, with a certificate:
  nginx:  server_name $domain;  client_max_body_size 0;
          location / { proxy_pass http://127.0.0.1:$port; proxy_request_buffering off; proxy_set_header Host \$host;
                       proxy_set_header X-Forwarded-For \$remote_addr; proxy_set_header X-Forwarded-Proto \$scheme; }
NOTE
else
  command -v caddy >/dev/null || apt-get install -y -q caddy >/dev/null
  printf '%s {\n\tencode gzip\n\treverse_proxy 127.0.0.1:%s\n}\n' "$domain" "$port" > /etc/caddy/$NAME.caddy
  touch /etc/caddy/Caddyfile
  grep -q "^import $NAME.caddy" /etc/caddy/Caddyfile || printf '\nimport %s.caddy\n' "$NAME" >> /etc/caddy/Caddyfile
  caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1 || die "Caddy does not accept /etc/caddy/Caddyfile."
  systemctl enable -q caddy
  systemctl reload-or-restart caddy
  if command -v ufw >/dev/null && [[ "$(ufw status)" == *"Status: active"* ]]; then
    ufw allow 80,443/tcp >/dev/null && echo "Opened ports 80 and 443 in the firewall (ufw)."
  fi
fi

step "Check from inside the service"
result=0
curl -fsS --max-time 200 -H "Authorization: Bearer $password" "http://127.0.0.1:$port/api/health?deep=1" | "$ROOT/venv/bin/python" -c '
import json, sys
r = json.load(sys.stdin)
for name, c in r["checks"].items():
    print("  ok  " if c["ok"] else " FAIL ", name + ":", c["info"])
sys.exit(not r["ok"])' || result=1

printf '\nAddress:  https://%s\nPassword: %s   (change it in %s, then: systemctl restart %s)\n' "$domain" "$password" "$SETTINGS" "$NAME"
echo "If the address does not open, allow ports 80 and 443 in your provider's firewall."
[ "$result" = 0 ] || die "One of the checks above failed and needs fixing first."
