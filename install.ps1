# Installs or updates Video Report on Windows, without administrator rights. Safe to run again:
#   irm https://raw.githubusercontent.com/Hamdam23/shortcut/HEAD/install.ps1 | iex
# (Only ASCII in this file: Windows PowerShell reads anything else wrongly.)
& {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    $PythonVersion = '3.13.17'
    $Root = Join-Path $env:USERPROFILE '.video-report'
    $Python = "$Root\python\python.exe"
    $System = "$env:SystemRoot\System32"

    function Step($text) { Write-Host "`n== $text" -ForegroundColor Cyan }
    function Run($what, [scriptblock]$command) {
        & $command
        if ($LASTEXITCODE -ne 0) { throw "$what did not work (code $LASTEXITCODE). Run this again." }
    }
    # Both work inside $temp with short names, because tar cannot open C:\Users\<a Russian name>\...
    function Download($url, $file) {
        Push-Location $temp
        try { Run "Downloading $url (is the internet connection ok?)" { & "$System\curl.exe" -fL --retry 3 --progress-bar -o $file $url } }
        finally { Pop-Location }
    }
    function Unpack($file) {
        Push-Location $temp
        try { Run "Unpacking $file" { & "$System\tar.exe" -xf $file } } finally { Pop-Location }
    }
    function Find-Claude {
        $found = @("$env:USERPROFILE\.local\bin\claude.exe", "$env:APPDATA\npm\node_modules\@anthropic-ai\claude-code\bin\claude.exe")
        # The Claude desktop app has the same name, and it would open a window instead of answering.
        $found += @(Get-Command claude.exe -CommandType Application -ErrorAction SilentlyContinue | ForEach-Object { $_.Source } |
            Where-Object { $_ -notmatch 'WindowsApps|AnthropicClaude' })
        $found | Where-Object { Test-Path $_ } | Select-Object -First 1
    }
    function New-Shortcut($place, $arguments) {
        # WScript.Shell can make a shortcut but loses Russian letters, Shell.Application keeps them but only changes one.
        $folder = [Environment]::GetFolderPath($place, 'Create')
        $draft = "$env:PUBLIC\video-report.lnk"
        $link = (New-Object -ComObject WScript.Shell).CreateShortcut($draft)
        $link.TargetPath = "$System\cmd.exe"
        $link.Save()
        Move-Item -Force $draft "$folder\Video Report.lnk"
        $link = (New-Object -ComObject Shell.Application).NameSpace($folder).ParseName('Video Report.lnk').GetLink
        $link.Path = "$Root\python\pythonw.exe"
        $link.Arguments = "-s -m app.launch $arguments"
        $link.WorkingDirectory = $Root
        $link.SetIconLocation("$Root\icon.ico", 0)
        $link.Save()
    }

    if (-not [Environment]::Is64BitOperatingSystem -or -not (Test-Path "$System\curl.exe")) {
        throw 'This needs a 64-bit Windows 10 or 11 with current updates.'
    }
    $env:PYTHONUTF8 = '1'
    $env:PYTHONNOUSERSITE = '1'
    foreach ($folder in "$Root\bin", "$Root\logs") { New-Item -ItemType Directory -Force $folder | Out-Null }
    $temp = "$Root\temp"
    if (Test-Path $temp) { Remove-Item -Recurse -Force $temp }
    New-Item -ItemType Directory $temp | Out-Null

    Step 'Claude Code'
    $claude = Find-Claude
    if (-not $claude) {
        Write-Host 'Claude Code writes the reports and is missing, so its own installer runs now.'
        Download 'https://claude.ai/install.ps1' 'claude.ps1'
        Run 'Installing Claude Code' { & "$System\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "$temp\claude.ps1" }
        $claude = Find-Claude
        if (-not $claude) { throw 'Claude Code was not installed. Install it from https://claude.com/claude-code and run this again.' }
    }
    $help = (& $claude --help) -join "`n"
    foreach ($flag in '--tools', '--json-schema', '--setting-sources', '--strict-mcp-config', '--no-session-persistence', '--effort') {
        if (-not $help.Contains($flag)) { throw "Your Claude Code is too old. Run: claude update   and start this again." }
    }
    Write-Host "$claude ($(& $claude --version))"
    if (-not $env:CI -and ((& $claude auth status) -join '') -notmatch '"loggedIn":\s*true') {
        Write-Host 'Please log in to Claude in the browser window that opens now.'
        & $claude auth login --claudeai
    }

    Step 'App'
    if ($PSScriptRoot -and (Test-Path "$PSScriptRoot\app\server.py")) {
        $source = $PSScriptRoot
    } else {
        Download 'https://codeload.github.com/Hamdam23/shortcut/zip/HEAD' 'app.zip'
        Unpack 'app.zip'
        $source = (Get-ChildItem $temp -Directory | Where-Object { Test-Path "$($_.FullName)\app\server.py" } | Select-Object -First 1).FullName
    }
    if (Test-Path "$Root\pid") {  # stop the version that is running now
        $old = Get-Process -Id (Get-Content "$Root\pid") -ErrorAction SilentlyContinue
        if ($old -and $old.Path -and $old.Path.StartsWith("$Root\python\", 'OrdinalIgnoreCase')) {
            & "$System\taskkill.exe" /F /T /PID $old.Id | Out-Null
            $old.WaitForExit(10000) | Out-Null
        }
        Remove-Item "$Root\pid"
    }
    if (Test-Path "$Root\app") { Remove-Item -Recurse -Force "$Root\app" }
    Copy-Item -Recurse "$source\app" "$Root\app"
    Copy-Item "$source\verify.py", "$source\icon.ico", "$source\requirements.txt" $Root

    Step 'Python (a private copy for this app)'
    if (-not (Test-Path $Python) -or (& $Python --version) -ne "Python $PythonVersion") {
        if (Test-Path "$Root\python") { Remove-Item -Recurse -Force "$Root\python" }
        Download "https://api.nuget.org/v3-flatcontainer/python/$PythonVersion/python.$PythonVersion.nupkg" 'python.zip'
        Unpack 'python.zip'
        Move-Item "$temp\tools" "$Root\python"
    }
    Write-Host 'Installing packages. The first time this takes a while and shows nothing. Please wait.'
    Run 'Installing the Python packages' {
        & $Python -m pip install -q -U --no-warn-script-location --disable-pip-version-check -r "$Root\requirements.txt"
    }

    Step 'ffmpeg'
    if (-not (Test-Path "$Root\bin\ffprobe.exe")) {
        Download 'https://github.com/yt-dlp/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip' 'ffmpeg.zip'
        Unpack 'ffmpeg.zip'
        Get-ChildItem $temp -Recurse -Include ffmpeg.exe, ffprobe.exe | Move-Item -Destination "$Root\bin" -Force
    }
    Remove-Item -Recurse -Force $temp

    Step 'Whisper model (1.6 GB, only the first time)'
    $settings = @{ CLAUDE_BIN = $claude; WHISPER_DEVICE = 'cpu' }
    foreach ($name in 'REPORT_MODEL', 'WHISPER_MODEL') {
        $value = [Environment]::GetEnvironmentVariable($name)
        if ($value) { $settings[$name] = $value }
    }
    $settings | ConvertTo-Json | Set-Content -Encoding UTF8 "$Root\settings.json"
    Push-Location $Root
    try {
        Run 'Downloading the Whisper model' { & $Python -m app.speech --download }
        if (Test-Path "$System\nvidia-smi.exe") {
            Write-Host 'There is an NVIDIA card. Trying it out, because it is much faster (1.2 GB download).'
            & $Python -m pip install -q --disable-pip-version-check nvidia-cublas-cu12 nvidia-cudnn-cu12
            & $Python -m app.speech --try-card
            if ($LASTEXITCODE -eq 0) {
                $settings.WHISPER_DEVICE = 'cuda'
                $settings | ConvertTo-Json | Set-Content -Encoding UTF8 "$Root\settings.json"
            } else {
                Write-Host 'The card cannot be used, so the processor does the work.'
                & $Python -m pip uninstall -q -y nvidia-cublas-cu12 nvidia-cudnn-cu12
            }
        }

        Step 'Icons and start'
        New-Shortcut 'Desktop' ''
        New-Shortcut 'Programs' ''
        New-Shortcut 'Startup' '--no-page'  # unfinished videos continue after a restart
        Run 'Starting the app' { & $Python -m app.launch --no-page }
    } finally { Pop-Location }

    Step 'Check'
    $url = "http://127.0.0.1:$(Get-Content "$Root\port")"
    $result = Invoke-RestMethod "$url/api/health?deep=1" -TimeoutSec 200
    $bad = 0
    foreach ($check in $result.checks.PSObject.Properties) {
        if ($check.Value.ok) { Write-Host "   ok   $($check.Name): $($check.Value.info)" }
        else { $bad++; Write-Host "  FAIL  $($check.Name): $($check.Value.info)" -ForegroundColor Red }
    }
    if ($env:CI) { return }
    if ($bad) { throw 'Something above needs fixing. Then run this again.' }
    Write-Host "`nReady: $url`nNext time use the Video Report icon on the desktop." -ForegroundColor Green
    Start-Process $url
}
