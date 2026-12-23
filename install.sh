#!/bin/bash
# Installs or updates Video Report on this Mac. Safe to run again.
set -euo pipefail
cd "$(dirname "$0")"

LABEL=local.video-report
ROOT="$HOME/.video-report"   # not in Documents or Desktop: macOS hides those from LaunchAgents
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"
step() { printf '\n== %s\n' "$*"; }
die() { printf '\n%s\n' "$*" >&2; exit 1; }

[ "$(uname -sm)" = "Darwin arm64" ] || die "This needs a Mac with Apple silicon."

step "System tools (Homebrew)"
if [ ! -x /opt/homebrew/bin/brew ]; then
  echo "Homebrew is missing. Its installer asks for your Mac password."
  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
fi
eval "$(/opt/homebrew/bin/brew shellenv)"
for formula in ffmpeg deno python@3.12; do   # deno: yt-dlp needs a JavaScript runtime for YouTube
  brew list --formula "$formula" >/dev/null 2>&1 || brew install "$formula"
done

step "Claude Code"
CLAUDE=""
for candidate in "$(/bin/zsh -lic 'whence -p claude' 2>/dev/null </dev/null | tail -1)" \
                 "$HOME/.local/bin/claude" "$HOME/.claude/local/claude" /opt/homebrew/bin/claude; do
  if [ -n "$candidate" ] && [ -x "$candidate" ]; then CLAUDE="$candidate"; break; fi
done
[ -n "$CLAUDE" ] || die "I could not find the claude command."
HELP="$("$CLAUDE" --help)"
for flag in --tools --json-schema --setting-sources --strict-mcp-config --no-session-persistence --disable-slash-commands --effort --system-prompt; do
  case "$HELP" in *"$flag"*) ;; *) die "Your Claude Code has no $flag. Run: claude update   and start this again." ;; esac
done
echo "$CLAUDE ($("$CLAUDE" --version))"
NODE="$(/bin/zsh -lic 'whence -p node' 2>/dev/null </dev/null | tail -1 || true)"   # only matters if claude came from npm

step "App and Python packages"
mkdir -p "$ROOT/logs" "$HOME/Library/LaunchAgents" "$HOME/Applications"
[ -x "$ROOT/venv/bin/python" ] || "$(brew --prefix python@3.12)/bin/python3.12" -m venv "$ROOT/venv"
"$ROOT/venv/bin/python" -m pip install -q -U pip
"$ROOT/venv/bin/python" -m pip install -q -U -r requirements.txt
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
rm -rf "$ROOT/app"
cp -R app "$ROOT/app"
cp open.sh "$ROOT/open.sh"

step "Whisper model (1.6 GB, only the first time)"
(cd "$ROOT" && venv/bin/python -c '
from app.config import WHISPER
from huggingface_hub import snapshot_download
print(snapshot_download(WHISPER["normal"]))')

step "LaunchAgent"
LABEL="$LABEL" ROOT="$ROOT" CLAUDE="$CLAUDE" NODE="$NODE" MODEL="${REPORT_MODEL:-sonnet}" \
"$ROOT/venv/bin/python" - "$PLIST" <<'PY'
import os, plistlib, sys
e, home = os.environ, os.environ["HOME"]
dirs = [os.path.dirname(e["CLAUDE"]), "/opt/homebrew/bin", os.path.dirname(e["NODE"]), "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
plistlib.dump({
    "Label": e["LABEL"],
    "ProgramArguments": [e["ROOT"] + "/venv/bin/python", "-m", "app"],
    "WorkingDirectory": e["ROOT"],
    "RunAtLoad": True,
    "KeepAlive": True,
    "ThrottleInterval": 5,
    "ProcessType": "Interactive",  # otherwise macOS slows it down as a background job
    "StandardOutPath": e["ROOT"] + "/logs/server.log",
    "StandardErrorPath": e["ROOT"] + "/logs/server.log",
    "EnvironmentVariables": {"PATH": ":".join(dict.fromkeys(d for d in dirs if d)), "HOME": home, "USER": e.get("USER", ""),
                             "LANG": "en_US.UTF-8", "PYTHONUNBUFFERED": "1", "CLAUDE_BIN": e["CLAUDE"], "REPORT_MODEL": e["MODEL"]},
}, open(sys.argv[1], "wb"))
PY
plutil -lint -s "$PLIST"
launchctl enable "$DOMAIN/$LABEL"
for _ in $(seq 20); do   # right after a bootout this can fail for a moment
  launchctl bootstrap "$DOMAIN" "$PLIST" 2>/dev/null && break
  sleep 1
done
URL=""
for _ in $(seq 60); do
  URL="http://127.0.0.1:$(cat "$ROOT/port" 2>/dev/null || echo 0)"
  curl -fs -o /dev/null "$URL/" && break
  URL=""; sleep 1
done
[ -n "$URL" ] || die "The server did not start. Look at $ROOT/logs/server.log"

step "Dock app"
APP="$HOME/Applications/Video Report.app"
rm -rf "$APP"
osacompile -o "$APP" -e "do shell script \"/bin/bash \" & quoted form of \"$ROOT/open.sh\""
{ # the icon is only decoration, so a problem here does not stop the installation
  cp icon.icns "$APP/Contents/Resources/applet.icns"
  rm -f "$APP/Contents/Resources/Assets.car"
  plutil -remove CFBundleIconName "$APP/Contents/Info.plist"
  codesign --force --sign - "$APP"
  touch "$APP"
} >/dev/null 2>&1 || true

step "Check from inside the LaunchAgent"
curl -fs --max-time 200 "$URL/api/health?deep=1" | "$ROOT/venv/bin/python" -c '
import json, sys
r = json.load(sys.stdin)
for name, c in r["checks"].items():
    print("  ok  " if c["ok"] else " FAIL ", name + ":", c["info"])
if not r["checks"]["claude login"]["ok"]:
    print("""
The login could not be used from the background service. Do this once:
  claude setup-token
and save the token it prints in ~/.video-report/claude-token, then run ./install.sh again.""")
sys.exit(not r["ok"])' || die "Something above needs fixing."

printf '\nReady: %s\nThe app is in %s. Drag it to the Dock.\n' "$URL" "$HOME/Applications"
