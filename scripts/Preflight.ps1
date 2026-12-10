<#
.SYNOPSIS
    Check a Windows host is actually ready before starting a long build.

.DESCRIPTION
    A planet build runs for a day or more. Every check here corresponds to a
    failure that otherwise surfaces hours in, after the download has completed
    and the import is halfway through.

.EXAMPLE
    .\Preflight.ps1
    .\Preflight.ps1 -Planet
#>
[CmdletBinding()]
param([switch]$Planet)

. "$PSScriptRoot\Common.ps1"

$problems = @()
$warnings = @()

function Ok    ($m) { Write-Host "[  ok  ] $m" -ForegroundColor DarkGreen }
function Bad   ($m) { Write-Host "[ FAIL ] $m" -ForegroundColor Red;    $script:problems += $m }
function Warn  ($m) { Write-Host "[ warn ] $m" -ForegroundColor Yellow; $script:warnings += $m }

Write-Step "Host"
Write-Host "    PowerShell $($PSVersionTable.PSVersion)"

# --- Docker -------------------------------------------------------------------
Write-Step "Docker"
try {
    Assert-Docker
    Ok "Docker is running in Linux container mode"
} catch { Bad $_.Exception.Message }

# --- curl.exe -----------------------------------------------------------------
try {
    $curl = Assert-Curl
    Ok "curl.exe at $curl"
} catch { Bad $_.Exception.Message }

# --- line endings -------------------------------------------------------------
Write-Step "Line endings"
$repo = Get-RepoRoot
$entrypoint = Join-Path $repo 'entrypoint.sh'
if (Test-Path -LiteralPath $entrypoint) {
    $bytes = [System.IO.File]::ReadAllBytes($entrypoint)
    $crlf = $false
    for ($i = 0; $i -lt [math]::Min($bytes.Length, 4096) - 1; $i++) {
        if ($bytes[$i] -eq 13 -and $bytes[$i + 1] -eq 10) { $crlf = $true; break }
    }
    if ($crlf) {
        # The Dockerfile strips these anyway, but a CRLF checkout usually means
        # core.autocrlf is rewriting every shell script in the tree.
        Warn "entrypoint.sh has CRLF endings. The Dockerfile strips them, but set 'git config core.autocrlf input' and re-clone to avoid surprises elsewhere."
    } else {
        Ok "shell scripts have LF endings"
    }
} else {
    Bad "entrypoint.sh not found; run this from the repository"
}

# --- disk ---------------------------------------------------------------------
Write-Step "Disk"
$dataDir = New-DirectoryIfMissing (Join-Path $repo 'data')
$needed = if ($Planet) { 500 } else { 15 }
$free = Get-DiskFreeGb -Path $dataDir
if ($null -eq $free) {
    Warn "could not determine free space"
} elseif ($free -lt $needed) {
    Bad "$free GB free where extracts and shards land; this build wants about $needed GB"
} else {
    Ok "$free GB free for extracts and shards"
}

# Docker's own storage is usually a separate virtual disk on C:, and it fills
# independently of the folder above.
$dockerRoot = & docker info --format '{{.DockerRootDir}}' 2>$null
if ($LASTEXITCODE -eq 0 -and $dockerRoot) {
    Write-Note "Docker stores images and layers under $dockerRoot inside the VM"
    Write-Note "On Docker Desktop that is a .vhdx under %LOCALAPPDATA%\Docker\wsl -- check that drive too"
}

# --- WSL2 memory --------------------------------------------------------------
Write-Step "WSL2"
$wslConfig = Join-Path $env:USERPROFILE '.wslconfig'
if (Test-Path -LiteralPath $wslConfig) {
    Ok "found $wslConfig"
    Get-Content -LiteralPath $wslConfig | ForEach-Object { Write-Note $_ }
} elseif ($Planet) {
    # WSL2 defaults to about half of host RAM. The builder holds a node
    # location index and, for the vocabulary pass, a token counter; on a
    # continent-sized extract the default cap is where it dies.
    Warn "no .wslconfig found. A planet build should raise the WSL2 memory cap; see scripts\wslconfig.sample"
} else {
    Ok "no .wslconfig needed for a regional build"
}

$hostGb = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB, 1)
Write-Note "host RAM: $hostGb GB"
if ($Planet -and $hostGb -lt 32) {
    Warn "$hostGb GB of host RAM is tight for a planet build. Use --index sparse_file_array (the default for planet) and expect it to be slow."
}

# --- summary ------------------------------------------------------------------
Write-Step "Summary"
if ($problems.Count) {
    Write-Host "$($problems.Count) blocking problem(s). Fix these before starting." -ForegroundColor Red
    exit 1
}
if ($warnings.Count) {
    Write-Host "$($warnings.Count) warning(s). The build will start, but read them first." -ForegroundColor Yellow
    exit 0
}
Write-Host "Ready." -ForegroundColor Green
