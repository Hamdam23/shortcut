import json
import os
import shutil
import sys
from pathlib import Path

MAC, WINDOWS = sys.platform == "darwin", sys.platform == "win32"

# Everything lives outside Documents/Desktop: macOS blocks LaunchAgents from reading those.
HOME = Path(os.environ.get("VIDEO_REPORT_HOME") or Path.home() / ".video-report")
DATA = HOME / "data"
MEDIA = DATA / "media"
EMPTY = DATA / "empty"  # working directory for claude, so it finds no project files
PORT_FILE = HOME / "port"
for d in (MEDIA, EMPTY):
    d.mkdir(parents=True, exist_ok=True)

PYTHON = sys.executable
if WINDOWS:
    # The installer leaves its findings here. It has no other way to pass them to a shortcut in the Start menu.
    if (HOME / "settings.json").exists():
        for key, value in json.loads((HOME / "settings.json").read_text("utf-8-sig")).items():
            os.environ.setdefault(key, value)
    folder = Path(sys.executable).parent
    PYTHON = str(folder / "python.exe")  # the app itself runs in pythonw.exe, which has no console
    os.environ["PATH"] = os.pathsep.join([str(HOME / "bin"), str(folder / "Scripts"), os.environ.get("PATH", "")])
    # For child processes: Windows would use an old code page for Russian text, and packages of another Python.
    os.environ.update(PYTHONUTF8="1", PYTHONNOUSERSITE="1", HF_HUB_DISABLE_SYMLINKS_WARNING="1",
                      HF_HUB_VERBOSITY="error")

CLAUDE = os.environ.get("CLAUDE_BIN") or shutil.which("claude") or "claude"
REPORT_MODEL = os.environ.get("REPORT_MODEL") or "sonnet"
PARALLEL = int(os.environ.get("REPORT_PARALLEL") or 3)

# On a Mac Whisper runs on the GPU with MLX, everywhere else with faster-whisper.
WHISPER = {
    "normal": os.environ.get("WHISPER_MODEL") or ("mlx-community/whisper-large-v3-turbo" if MAC else "large-v3-turbo"),
    "better": "mlx-community/whisper-large-v3-mlx" if MAC else "large-v3",
}
YTDLP = "yt-dlp[default]" if MAC else "yt-dlp[default,deno]"  # YouTube needs a JavaScript runtime: Deno, from Homebrew on a Mac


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
