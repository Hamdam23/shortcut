# Video Report

Paste a YouTube link to a Russian video, get a complete English report. Runs on your own Windows PC or Mac.

## Windows: install or update

Needs a 64-bit Windows 10 or 11 and about 4 GB of free disk. Open **PowerShell** (not as administrator) and paste:

```powershell
irm https://raw.githubusercontent.com/Hamdam23/shortcut/HEAD/install.ps1 | iex
```

It installs Claude Code if it is missing and asks for the login, puts Python, ffmpeg and the app in
`%USERPROFILE%\.video-report` and the Whisper model in `%USERPROFILE%\.cache\huggingface`, and makes a **Video Report** icon on the desktop. The app starts with Windows, so unfinished
videos continue. With an NVIDIA card Whisper runs on it, otherwise on the processor.

## The report

- **Overview**: every question is a coloured tile. Press one to see what was said and a better answer.
- **Cards**: practise the same questions yourself. What you know is remembered in that browser.
- **Pictures**: up to 10 hard answers, drawn step by step.
- **Full text**: everything, with Markdown to copy or download.

Short answers and pictures are made right after the report, while you can already read it. For an older report press
**Make them** on its Overview.

## On a phone or another laptop

On the computer with Video Report press **Open on phone or laptop**, under the history. Windows asks for permission once.
Then scan the code with the phone, or open the address on the laptop and type the password. Both have to be in the same
Wi-Fi, and the computer has to stay on. It is off until you turn it on. Turn it off in a public Wi-Fi: the connection is
plain http, protected by the password and the Wi-Fi only.

## Mac: install or update

Needs a Mac with Apple silicon and Claude Code, logged in.

```bash
git clone https://github.com/Hamdam23/shortcut.git ~/shortcut
cd ~/shortcut && ./install.sh
```

It installs ffmpeg, Deno and Python with Homebrew, sets up the app in `~/.video-report`, starts it at login with a
LaunchAgent, puts **Video Report** in `~/Applications`, and checks from inside the LaunchAgent that everything works.

To update: `cd ~/shortcut && git pull && ./install.sh`

## Test with the real video

Mac:

```bash
./verify.py
```

Windows:

```powershell
cd ~\.video-report; .\python\python.exe verify.py
```

Runs https://www.youtube.com/watch?v=Lyw2rz4m-Nw from start to finish and prints what passed.
If a job stops, run it again: finished steps are not repeated.

## Good to know

- Address: `http://127.0.0.1:8765`, or the next free port. The current one is in `~/.video-report/port`.
- Russian captions are used if the video has them, made by people first, then automatic ones. "Better quality" ignores
  automatic captions and transcribes with Whisper large-v3 (3 GB download the first time).
- The report is written by `claude -p` on your subscription. At a usage limit the job waits and continues by itself.
- Another model: `REPORT_MODEL=opus ./install.sh`, on Windows `$env:REPORT_MODEL = "opus"` before the install command.
- Closing the lid still puts the computer to sleep. The job continues when it wakes up.
- Log: `~/.video-report/logs/server.log`

## Remove

Windows (this also deletes the reports):

```powershell
taskkill /F /T /PID (Get-Content ~\.video-report\pid)
Remove-Item -Recurse -Force ~\.video-report
'Desktop', 'Programs', 'Startup' | ForEach-Object { Remove-Item "$([Environment]::GetFolderPath($_))\Video Report.lnk" }
Remove-Item -Recurse -Force ~\.cache\huggingface\hub\models--*faster-whisper*
```

If you used it on other devices, also run this as administrator: `netsh advfirewall firewall delete rule name="Video Report"`

Mac:

```bash
launchctl bootout gui/$(id -u)/local.video-report
rm -rf ~/.video-report ~/Library/LaunchAgents/local.video-report.plist "$HOME/Applications/Video Report.app"
```

## Development

```bash
~/.video-report/venv/bin/python -m pip install pytest httpx
~/.video-report/venv/bin/python -m pytest tests
```

On a push, GitHub installs and uses the app on a real Windows machine (`tests/check_windows.py`).

`app/speech.py` speech to text, `app/pipeline.py` the report steps, `app/llm.py` the `claude -p` call,
`app/frames.py` code on screen, `app/render.py` Markdown, `app/visual.py` tiles, cards and pictures, `app/worker.py` the queue, `app/server.py` and `app/index.html` the page.
