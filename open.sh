#!/bin/bash
# Used by the Dock app: start the server if it is not running, then open the page.
label=local.video-report
launchctl kickstart "gui/$(id -u)/$label" 2>/dev/null ||
  launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/$label.plist" 2>/dev/null
for _ in $(seq 60); do
  url="http://127.0.0.1:$(cat "$HOME/.video-report/port" 2>/dev/null || echo 8765)"
  curl -fs -o /dev/null "$url/" && break
  sleep 0.5
done
open "$url"
