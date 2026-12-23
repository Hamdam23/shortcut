import os
import shutil
from pathlib import Path

# Everything lives outside Documents/Desktop: macOS blocks LaunchAgents from reading those.
HOME = Path(os.environ.get("VIDEO_REPORT_HOME") or Path.home() / ".video-report")
DATA = HOME / "data"
MEDIA = DATA / "media"
EMPTY = DATA / "empty"  # working directory for claude, so it finds no project files
PORT_FILE = HOME / "port"
for d in (MEDIA, EMPTY):
    d.mkdir(parents=True, exist_ok=True)

CLAUDE = os.environ.get("CLAUDE_BIN") or shutil.which("claude") or "claude"
REPORT_MODEL = os.environ.get("REPORT_MODEL") or "sonnet"
PARALLEL = int(os.environ.get("REPORT_PARALLEL") or 3)

WHISPER = {
    "normal": "mlx-community/whisper-large-v3-turbo",
    "better": "mlx-community/whisper-large-v3-mlx",
}


def hms(sec):
    sec = max(0, int(sec))
    return f"{sec // 3600}:{sec // 60 % 60:02d}:{sec % 60:02d}"


def parse_hms(text):
    """'0:33:12' or '33:12' -> seconds, None if it is not a time."""
    try:
        parts = [int(p) for p in str(text).strip(" []()").split(".")[0].split(":")]
    except ValueError:
        return None
    if not 2 <= len(parts) <= 3 or any(p < 0 for p in parts):
        return None
    sec = 0
    for p in parts:
        sec = sec * 60 + p
    return sec
