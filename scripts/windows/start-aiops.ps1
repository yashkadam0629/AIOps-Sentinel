# AIOps Sentinel - one-click setup and start for Windows.
# Safe to run again: every step skips work that is already done.
# Writes a log to start-aiops.log next to the project folder.

param(
    [string]$Root = (Split-Path -Parent $MyInvocation.MyCommand.Path)
)

$ErrorActionPreference = "Continue"
# When run from inside the project (scripts\windows), use the project's parent folder as root.
$inside = Resolve-Path (Join-Path $Root "..\..") -ErrorAction SilentlyContinue
if ($inside -and (Test-Path (Join-Path $inside "run.py"))) { $Root = Split-Path -Parent $inside }
$Project = Join-Path $Root "AIOps-Sentinel"
$Zip = Join-Path $Root "AIOps-Sentinel-v1.0.zip"
$Log = Join-Path $Root "start-aiops.log"
"" | Out-File $Log -Encoding utf8

function Say($msg) {
    $line = "[{0}] {1}" -f (Get-Date -Format "HH:mm:ss"), $msg
    Write-Host $line -ForegroundColor Cyan
    Add-Content -Path $Log -Value $line -Encoding utf8
}
function Run($label, [scriptblock]$cmd) {
    Say "START $label"
    $output = & $cmd 2>&1 | Out-String
    Add-Content -Path $Log -Value $output -Encoding utf8
    Write-Host $output
    if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne $null) {
        Say "FAILED $label (exit code $LASTEXITCODE)"
        return $false
    }
    Say "OK $label"
    return $true
}
function Rest($arr) { if ($arr.Length -gt 1) { return $arr[1..($arr.Length - 1)] } else { return @() } }
function Stop-Here($msg) {
    Say "STOPPED: $msg"
    Write-Host "`n$msg" -ForegroundColor Yellow
    Read-Host "Press Enter to close"
    exit 1
}

Say "AIOps Sentinel setup started in $Root"

# 1. Unpack
if (-not (Test-Path (Join-Path $Project "run.py"))) {
    if (-not (Test-Path $Zip)) { Stop-Here "Project zip not found at $Zip" }
    Say "Unpacking $Zip"
    Expand-Archive -Path $Zip -DestinationPath $Root -Force
}
Set-Location $Project
Say "Project folder: $Project"

# 2. Python 3.11+ (use installed interpreters directly: the "py" launcher can stop and
#    wait at a hidden prompt when asked for a version that is not installed)
$Py = $null
$ver = $null
$candidates = @()
foreach ($name in @("python", "python3")) {
    $cmd = Get-Command $name -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -notlike "*WindowsApps*") { $candidates += $cmd.Source }
}
$candidates += Get-ChildItem -Path "C:\Python3*\python.exe", "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe", "$env:LOCALAPPDATA\Python\*\python.exe" -ErrorAction SilentlyContinue |
    Sort-Object FullName -Descending | ForEach-Object { $_.FullName }
foreach ($exe in ($candidates | Select-Object -Unique)) {
    $out = & $exe -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
    if ($LASTEXITCODE -eq 0 -and $out -match '^\d+\.\d+$' -and ([version]$out -ge [version]"3.11")) {
        $Py = @($exe); $ver = $out; break
    }
}
if (-not $Py) { Stop-Here "Python 3.11 or newer was not found. Install Python 3.12 from python.org (tick 'Add python.exe to PATH'), then run this again." }
Say "Using Python: $($Py[0]) ($ver)"

# 3. Docker
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { Stop-Here "Docker was not found. Install Docker Desktop, start it, then run this again." }
docker info *> $null
if ($LASTEXITCODE -ne 0) {
    $dd = Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"
    if (Test-Path $dd) { Say "Starting Docker Desktop..."; Start-Process $dd }
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Seconds 5
        docker info *> $null
        if ($LASTEXITCODE -eq 0) { break }
    }
    if ($LASTEXITCODE -ne 0) { Stop-Here "Docker Desktop is not running. Start it, wait until it says 'Engine running', then run this again." }
}
Say "Docker is running"

# 4. Virtual environment + dependencies
$VenvPy = Join-Path $Project ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPy)) {
    $exe = $Py[0]; $args0 = Rest $Py
    if (-not (Run "create virtual environment" { & $exe @args0 -m venv .venv })) { Stop-Here "Could not create the virtual environment." }
}
if (-not (Test-Path ".venv\.deps-installed")) {
    Run "upgrade pip" { & $VenvPy -m pip install --upgrade pip } | Out-Null
    if (-not (Run "install dependencies (several minutes)" { & $VenvPy -m pip install -r backend\requirements.txt })) {
        Stop-Here "Dependency installation failed. See $Log."
    }
    New-Item ".venv\.deps-installed" -ItemType File -Force | Out-Null
}

# 5. Configuration
if (-not (Test-Path ".env")) {
    Run "create .env with random secrets" { & $VenvPy scripts\setup.py } | Out-Null
}

# 6. Containers
if (-not (Run "start Docker services (first run builds images, several minutes)" {
        docker compose --env-file .env -f infrastructure\docker-compose.yml up -d --build })) {
    Stop-Here "docker compose failed. See $Log."
}
Say "Waiting for PostgreSQL to become healthy"
for ($i = 0; $i -lt 60; $i++) {
    $state = docker inspect -f "{{.State.Health.Status}}" aiops-postgres 2>$null
    if ($state -eq "healthy") { break }
    Start-Sleep -Seconds 3
}
if ($state -ne "healthy") { Stop-Here "PostgreSQL did not become healthy (state: $state)." }
Say "PostgreSQL is healthy"
Start-Sleep -Seconds 3

# 7. Database and sample data
if (-not (Run "database migrations" { & $VenvPy -m alembic upgrade head })) { Stop-Here "Migrations failed. See $Log." }
$env:AIOPS_MIGRATE_TEST_DB = "1"
Run "test database migrations" { & $VenvPy -m alembic upgrade head } | Out-Null
Remove-Item Env:AIOPS_MIGRATE_TEST_DB
if (-not (Run "seed services and users" { & $VenvPy scripts\seed_database.py })) { Stop-Here "Seeding failed. See $Log." }
if (-not (Run "seed knowledge base (downloads the embedding model once)" { & $VenvPy scripts\seed_knowledge.py })) {
    Say "Knowledge seeding failed; the platform still works. See the log."
}

# 8. Start the server in its own window and open the browser
Say "Starting the API server in a new window"
Start-Process -FilePath $VenvPy -ArgumentList "run.py" -WorkingDirectory $Project
for ($i = 0; $i -lt 40; $i++) {
    Start-Sleep -Seconds 2
    try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/health" -TimeoutSec 3
        Say ("Health: " + $health.status + " | " + (($health.components | ForEach-Object { "$($_.name)=$($_.ok)" }) -join ", "))
        break
    } catch { }
}
if (-not $health) { Stop-Here "The server did not answer on http://127.0.0.1:8000. Check the server window for errors." }

Say "READY: open http://127.0.0.1:8000 and sign in with a demo account from .env (SEED_*_PASSWORD)"
Start-Process "http://127.0.0.1:8000"
Write-Host "`nAIOps Sentinel is running. Keep the server window open. Demo logins are in $Project\.env" -ForegroundColor Green
Read-Host "Press Enter to close this setup window"
