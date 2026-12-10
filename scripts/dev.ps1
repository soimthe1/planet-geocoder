# planet-geocoder developer commands. Run from anywhere: .\scripts\dev.ps1 <command> [options]
#
#   setup      create .venv (Python 3.11, for tests and local runs) and create .env from .env.example
#   start      stop the old container, start the dev service (docker-compose.yaml, data\geocode.sqlite)
#              in this window, wait until healthy, open the console. Ctrl+C stops it
#   stop       stop the dev service
#   status     show the dev container and port 8080
#   logs       follow the dev service logs
#   test       run the pytest suite in .venv (synthetic fixture, no Docker)
#   build      bake the EXISTING data\geocode.sqlite into planet-geocoder:latest, self-test it and save it
#              to dist\planet-geocoder-<timestamp>.tar (no OSM import; run refresh first if there is no database)
#   refresh    scripts\Refresh.ps1: download OSM, build the database, bake, self-test, bundle (options pass through)
#   planet     scripts\Build-Planet.ps1: planet / continent shards (options pass through)
#   preflight  scripts\Preflight.ps1: disk, Docker, curl.exe, WSL2 checks (options pass through)
#   wheels     scripts\Fetch-Wheels.ps1: download Linux wheels for an offline image build

param(
    [Parameter(Position = 0)]
    [ValidateSet("setup", "start", "stop", "status", "logs", "test", "build",
                 "refresh", "planet", "preflight", "wheels", "help")]
    [string]$Command = "help",

    [Parameter(ValueFromRemainingArguments = $true)]
    [object[]]$Rest = @()
)

# Continue, not Stop: Windows PowerShell 5.1 turns any stderr line from a native
# tool (docker/pip progress) into a terminating error under Stop. Every native
# call below checks $LASTEXITCODE instead.
$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $PSScriptRoot
$Py = Join-Path $Root ".venv\Scripts\python.exe"
$Compose = Join-Path $Root "docker-compose.yaml"
$Database = Join-Path $Root "data\geocode.sqlite"
$Image = "planet-geocoder"
$BaseTag = "1.0"
$Port = 8080

function Say($text, $color = "Cyan") { Write-Host $text -ForegroundColor $color }

function Invoke-ProjectScript($name) {
    # Pass "-Name value" / "-Switch" tokens on as named parameters.
    $named = @{}; $positional = @()
    for ($i = 0; $i -lt $Rest.Count; $i++) {
        if ("$($Rest[$i])" -match '^-(\w+)$') {
            if ($i + 1 -lt $Rest.Count -and "$($Rest[$i + 1])" -notmatch '^-[A-Za-z]') { $named[$Matches[1]] = $Rest[$i + 1]; $i++ }
            else { $named[$Matches[1]] = $true }
        } else { $positional += $Rest[$i] }
    }
    & (Join-Path $PSScriptRoot $name) @positional @named
}

function Assert-Database {
    if (-not (Test-Path $Database)) {
        throw "data\geocode.sqlite not found. Build it once with: .\scripts\dev.ps1 refresh -SkipBundle (downloads OSM and imports it; slow)"
    }
}

function Stop-Dev {
    & docker compose -f $Compose down 2>$null | Out-Null
    # The same container name is used by Install.ps1 and the production compose file.
    & docker rm -f planet-geocoder 2>$null | Out-Null
}

function Wait-Http($url, $seconds = 120) {
    $deadline = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $deadline) {
        try { Invoke-WebRequest $url -UseBasicParsing -TimeoutSec 3 | Out-Null; return $true } catch { Start-Sleep -Seconds 1 }
    }
    return $false
}

switch ($Command) {
    "setup" {
        if (-not (Test-Path $Py)) {
            Say "Creating .venv (Python 3.11)..."
            & py -3.11 -m venv (Join-Path $Root ".venv")
            if ($LASTEXITCODE) { throw "Could not create the venv - is Python 3.11 installed (py -3.11)?" }
        }
        Say "Installing packages (requirements-dev.txt)..."
        & $Py -m pip install --disable-pip-version-check -q -r (Join-Path $Root "requirements-dev.txt")
        if ($LASTEXITCODE) { throw "pip install failed." }
        $envFile = Join-Path $Root ".env"
        if (-not (Test-Path $envFile)) {
            Copy-Item (Join-Path $Root ".env.example") $envFile
            Say "Created .env from .env.example (secrets only). Settings are in config\config.yaml." Yellow
        }
        Say "Setup complete. Next: .\scripts\dev.ps1 test, or .\scripts\dev.ps1 start" Green
    }

    "start" {
        if (-not (Test-Path (Join-Path $Root ".env"))) { throw ".env missing - run: .\scripts\dev.ps1 setup" }
        Assert-Database
        Say "Stopping any previous container..."
        Stop-Dev
        Say "Building and starting the dev service..."
        & docker compose -f $Compose up -d --build geocoder
        if ($LASTEXITCODE) { throw "docker compose up failed." }
        try {
            if (-not (Wait-Http "http://localhost:$Port/healthz")) {
                & docker compose -f $Compose logs --tail 50 geocoder
                throw "Service did not answer on port $Port within 120s - see the log above."
            }
            Say "Ready: http://localhost:$Port/  (API docs /docs). Ctrl+C stops it." Green
            Start-Process "http://localhost:$Port/"
            & docker compose -f $Compose logs -f geocoder
        }
        finally { Stop-Dev }
    }

    "stop" { Stop-Dev; Say "Dev service stopped." Green }

    "status" {
        & docker compose -f $Compose ps
        $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($conn) { Say "port ${Port}: in use (PID $($conn.OwningProcess))" Green } else { Say "port ${Port}: free" Yellow }
    }

    "logs" { & docker compose -f $Compose logs -f }

    "test" {
        if (-not (Test-Path $Py)) { throw ".venv missing - run: .\scripts\dev.ps1 setup" }
        Push-Location $Root
        try { & $Py -m pytest tests -q }
        finally { Pop-Location }
        if ($LASTEXITCODE) { throw "Tests failed." }
        Say "All tests passed." Green
    }

    "build" {
        Assert-Database
        # Context is the repo root; .dockerignore is an allow-list (code, config,
        # data\geocode.sqlite) so .venv, OSM extracts, dist\ and .env* stay out.
        Say "Building base image ${Image}:${BaseTag}..."
        & docker build -t "${Image}:${BaseTag}" $Root
        if ($LASTEXITCODE) { throw "docker build (base image) failed." }
        $label = "geocode.sqlite@{0:yyyyMMdd}" -f (Get-Item $Database).LastWriteTimeUtc
        Say "Baking data\geocode.sqlite into ${Image}:latest ($label)..."
        & docker build -f (Join-Path $Root "Dockerfile.bundled") `
            --build-arg "BASE_IMAGE=${Image}:${BaseTag}" --build-arg "DATA_LABEL=$label" `
            -t "${Image}:latest" $Root
        if ($LASTEXITCODE) { throw "docker build (bundled image) failed." }
        Say "Self-test..."
        & docker run --rm "${Image}:latest" selftest
        if ($LASTEXITCODE) { throw "Self-test failed; nothing saved." }
        $dist = Join-Path $Root "dist"
        New-Item -ItemType Directory -Force $dist | Out-Null
        $tar = Join-Path $dist ("planet-geocoder-{0}.tar" -f (Get-Date -Format "yyyyMMdd-HHmm"))
        Say "Saving image to $tar ..."
        & docker save -o $tar "${Image}:latest"
        if ($LASTEXITCODE) { throw "docker save failed." }
        Say ("Done: {0} ({1:N0} MB)" -f $tar, ((Get-Item $tar).Length / 1MB)) Green
        Say "Copy to the target: the .tar, docker-compose.prod.yaml, .env.prod.example, config\, FIRST_DEPLOYMENT.md" Green
    }

    "refresh"   { Invoke-ProjectScript "Refresh.ps1" }
    "planet"    { Invoke-ProjectScript "Build-Planet.ps1" }
    "preflight" { Invoke-ProjectScript "Preflight.ps1" }
    "wheels"    { Invoke-ProjectScript "Fetch-Wheels.ps1" }

    default { Get-Content $PSCommandPath -TotalCount 15 | ForEach-Object { $_ -replace "^# ?", "" } }
}
