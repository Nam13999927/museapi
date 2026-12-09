param(
    [switch]$MigrateWsl,
    [switch]$NoShortcut
)

$ErrorActionPreference = "Stop"

$RepoDir = Split-Path -Parent $PSScriptRoot
$MuseHome = Join-Path $env:LOCALAPPDATA "museapi"
$VenvDir = Join-Path $MuseHome "venv"
$VenvPy = Join-Path $VenvDir "Scripts\python.exe"
$VenvPyW = Join-Path $VenvDir "Scripts\pythonw.exe"
$DataDir = Join-Path $MuseHome "data"
$LogsDir = Join-Path $MuseHome "logs"
$ProfilesDir = Join-Path $MuseHome "profiles"

function Find-Python310Plus {
    $candidates = @()
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        try {
            $p = (& $pyLauncher.Source -3 -c "import sys; print(sys.executable)" 2>$null).Trim()
            if ($p -and (Test-Path $p)) { $candidates += $p }
        } catch {}
    }
    foreach ($name in @("python", "python3")) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd -and $cmd.Source) { $candidates += $cmd.Source }
    }
    foreach ($glob in @(
        "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe",
        "C:\Program Files\Python3*\python.exe"
    )) {
        Get-Item $glob -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object {
            $candidates += $_.FullName
        }
    }
    foreach ($exe in ($candidates | Select-Object -Unique)) {
        if (-not (Test-Path $exe)) { continue }
        try {
            $ok = (& $exe -c "import sys; print(int(sys.version_info >= (3, 10)))" 2>$null).Trim()
            if ($ok -eq "1") { return $exe }
        } catch {}
    }
    return $null
}

Write-Host "[1/5] Checking Windows Python (>= 3.10)..."
$SysPy = Find-Python310Plus
if (-not $SysPy) {
    Write-Host ""
    Write-Host "[!] Khong tim thay Python 3.10 tro len tren may." -ForegroundColor Red
    Write-Host "    Vui long tai va cai dat Python tai: https://www.python.org/downloads/"
    Write-Host "    Luu y: tick chon 'Add Python to PATH' khi cai dat, sau do chay lai file nay."
    throw "Python 3.10+ is required."
}
Write-Host "  Using Python: $SysPy"

$BrowserCandidates = @(
    "C:\Program Files\Google\Chrome\Application\chrome.exe",
    "C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe",
    "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "C:\Program Files\Microsoft\Edge\Application\msedge.exe"
)
$BrowserFound = $BrowserCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $BrowserFound) {
    Write-Host "  [!] Canh bao: Khong tim thay Google Chrome hoac Microsoft Edge." -ForegroundColor Yellow
    Write-Host "      Tai Google Chrome tai: https://www.google.com/chrome/"
} else {
    Write-Host "  Browser found: $BrowserFound"
}

New-Item -ItemType Directory -Force -Path $MuseHome, $DataDir, $LogsDir, $ProfilesDir | Out-Null

Write-Host "[2/5] Creating virtual environment and installing packages..."
if (-not (Test-Path $VenvPy)) {
    & $SysPy -m venv $VenvDir
    if ($LASTEXITCODE -ne 0) { throw "Failed to create virtual environment (exit $LASTEXITCODE)." }
}
& $VenvPy -m pip install --upgrade pip -q
if ($LASTEXITCODE -ne 0) { throw "Failed to upgrade pip (exit $LASTEXITCODE)." }
& $VenvPy -m pip install -r (Join-Path $RepoDir "requirements.txt") pystray Pillow -q
if ($LASTEXITCODE -ne 0) { throw "Failed to install Python dependencies (exit $LASTEXITCODE)." }

Write-Host "[3/5] Preparing Muse icon..."
$RepoIco = Join-Path $RepoDir "assets\muse.ico"
$HomeIco = Join-Path $MuseHome "muse.ico"
if (-not (Test-Path $RepoIco)) {
    try {
        & $VenvPy (Join-Path $RepoDir "scripts\fetch_muse_icon.py")
    } catch {
        Write-Host "  Icon fetch skipped (offline); fallback icon will be used." -ForegroundColor Yellow
    }
}
if (Test-Path $RepoIco) {
    Copy-Item -Force $RepoIco $HomeIco
}

if ($MigrateWsl) {
    Write-Host "[4/5] Migrating legacy WSL data (opt-in -MigrateWsl)..."
    $WinHomeWsl = (& wsl -e wslpath -u $MuseHome).Trim()
    if ($LASTEXITCODE -eq 0 -and $WinHomeWsl) {
        & wsl -e bash -lc "systemctl --user disable --now museapi.service 2>/dev/null || true"
        & wsl -e bash -lc "pkill -f '.wsl-keeper.lock' 2>/dev/null || true"
        & wsl -e bash -lc "test -f ~/.local/share/museapi/.env && cp -n ~/.local/share/museapi/.env '$WinHomeWsl/.env' || true"
        & wsl -e bash -lc "mkdir -p '$WinHomeWsl/data' && test -d ~/.local/share/museapi/data && cp -rn ~/.local/share/museapi/data/. '$WinHomeWsl/data/' || true"
    }
    $WinEnvFile = Join-Path $MuseHome ".env"
    if (Test-Path $WinEnvFile) {
        $envLines = Get-Content -Path $WinEnvFile -Encoding UTF8 | Where-Object {
            $_ -notmatch '^\s*MUSE2API_CHROMIUM\s*=\s*/'
        }
        [IO.File]::WriteAllText($WinEnvFile, (($envLines -join "`r`n") + "`r`n"), [Text.UTF8Encoding]::new($false))
    }
} else {
    Write-Host "[4/5] Runtime home isolated at: $MuseHome"
}

if (-not $NoShortcut) {
    Write-Host "[5/5] Creating Desktop shortcut MuseAPI.lnk..."
    $DesktopDir = [Environment]::GetFolderPath("Desktop")
    $DesktopLnk = Join-Path $DesktopDir "MuseAPI.lnk"
    $Wsh = New-Object -ComObject WScript.Shell
    $Sc = $Wsh.CreateShortcut($DesktopLnk)
    $Sc.TargetPath = $VenvPyW
    $Sc.Arguments = "`"$RepoDir\scripts\museapi_tray.py`""
    $Sc.WorkingDirectory = $RepoDir
    if (Test-Path $HomeIco) {
        $Sc.IconLocation = "$HomeIco,0"
    }
    $Sc.Description = "MuseAPI Local Gateway (System Tray)"
    $Sc.Save()
    Write-Host "  Shortcut created: $DesktopLnk"
} else {
    Write-Host "[5/5] Skipped Desktop shortcut (-NoShortcut)."
}

Write-Host ""
Write-Host "DONE! Cai dat MuseAPI thanh cong." -ForegroundColor Green
Write-Host "  - Du lieu & API Key luu rieng tai: $MuseHome"
Write-Host "  - Mo ung dung bang bieu tuong 'MuseAPI' ngoai Desktop (tu dong dang nhap trang quan tri)."
