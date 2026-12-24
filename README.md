# Video Report

Paste a YouTube link to a Russian video, get a complete English report. A private web app on your own server, used from
any browser: Mac, Windows, phone. One user, one password.

## Install or update

Needs Ubuntu or Debian, about 4 GB of memory and 6 GB of disk. No graphics card needed; an NVIDIA one is used if CUDA works.

The repository is private, so copy it from a computer that has it:

```bash
scp -r shortcut you@your-server:
```

Then on the server:

```bash
cd shortcut && sudo ./install.sh report.example.com
```

Without a domain, leave it out: the address is then `https://<server-ip>.sslip.io`. The installer asks you once to log in to
Claude (open a link, paste the code), and prints the address and the password at the end.

It creates the user `video-report`, puts everything in `/opt/video-report`, runs it as a systemd service, and sets up HTTPS
with Caddy. If another web server already uses port 80 or 443, it leaves that alone and prints what to add to it.

## On your devices

Open the address and log in. To get it as an app: Chrome or Edge on Windows and Mac: install icon in the address bar.
Samsung: browser menu, "Add to Home screen". Safari on Mac: File, "Add to Dock".

## Test with the real video

```bash
sudo ./verify.py
```

Runs https://www.youtube.com/watch?v=Lyw2rz4m-Nw from start to finish through the service and prints what passed.
If a job stops, run it again: finished steps are not repeated.

## Good to know

- YouTube often refuses servers in data centres. The app does not work around that: it tells you, and you upload an audio or
  video file instead, from any device.
- Russian captions are used if the video has them, made by people first, then automatic ones. "Better quality" ignores
  automatic captions and transcribes with Whisper large-v3 (3 GB download the first time, much slower without a GPU).
- The report is written by `claude -p` on your subscription. At a usage limit the job waits and continues by itself.
- Settings: `/etc/video-report.env` (password, port, `REPORT_MODEL`, `WHISPER_MODEL`), then `sudo systemctl restart video-report`
- Claude login expired: `sudo ./install.sh login`
- Log: `journalctl -u video-report -f`
- Backup: `/opt/video-report/data`

## Remove

```bash
sudo systemctl disable --now video-report
sudo rm -rf /opt/video-report /etc/video-report.env /etc/systemd/system/video-report.service /etc/caddy/video-report.caddy
sudo sed -i '/^import video-report.caddy/d' /etc/caddy/Caddyfile && sudo systemctl reload caddy
sudo userdel video-report
```

## Development

```bash
pip install -r requirements.txt pytest httpx
python -m pytest tests
VIDEO_REPORT_HOME=/tmp/report APP_PASSWORD=a-long-password python -m app
```

`app/speech.py` speech to text, `app/pipeline.py` the report steps, `app/llm.py` the `claude -p` call,
`app/frames.py` code on screen, `app/render.py` Markdown, `app/worker.py` the queue, `app/server.py`, `app/auth.py` and
`app/index.html` the page.
