<#
.SYNOPSIS
    Air-gapped side, when that side is also Windows.

.DESCRIPTION
    Run from inside a transferred bundle folder. Verifies checksums, loads the
    image, self-tests it, and starts the service. No network access, no
    volumes, no external data.

.EXAMPLE
    .\Install.ps1
    .\Install.ps1 -Port 9090
#>
[CmdletBinding()]
param(
    [int]$Port = 8080,
    [switch]$SkipVerify
)

. "$PSScriptRoot\Common.ps1"

Push-Location $PSScriptRoot
try {
    Assert-Docker

    $tarball = Get-ChildItem -LiteralPath . -Filter 'planet-geocoder-*.tar.gz' |
        Select-Object -First 1
    if (-not $tarball) { throw "no image tarball found in $PSScriptRoot" }

    if (-not $SkipVerify) {
        Write-Step "Verifying checksums"
        if (-not (Test-Sha256Sums -Directory $PSScriptRoot)) {
            throw "checksum verification failed; do not deploy this bundle"
        }
    }

    Write-Step "Loading image"
    # docker load reads gzip directly, which avoids decompressing to disk and
    # avoids a PowerShell pipe carrying binary.
    $loaded = & docker load --input $tarball.FullName
    if ($LASTEXITCODE -ne 0) { throw "docker load failed" }
    $imageRef = ($loaded | Select-String -Pattern 'Loaded image:\s*(.+)$' |
        Select-Object -First 1).Matches.Groups[1].Value.Trim()
    if (-not $imageRef) { throw "could not determine the loaded image name" }
    Write-Note "loaded $imageRef"

    Write-Step "Data in this image"
    Invoke-Native docker run --rm $imageRef selftest

    Write-Step "Starting the service"
    docker rm -f planet-geocoder 2>&1 | Out-Null
    Invoke-Native docker run -d --name planet-geocoder --restart unless-stopped `
        -p "${Port}:8080" --read-only --tmpfs /tmp `
        --security-opt 'no-new-privileges:true' $imageRef

    Write-Step "Waiting for health"
    $healthy = $false
    foreach ($attempt in 1..40) {
        Start-Sleep -Seconds 1
        try {
            $r = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/healthz" `
                -UseBasicParsing -TimeoutSec 3
            if ($r.StatusCode -eq 200) {
                Write-Note "healthy after ${attempt}s"
                $healthy = $true
                break
            }
        } catch { }
    }

    if (-not $healthy) {
        Write-Host "Service did not become healthy. Recent logs:" -ForegroundColor Red
        docker logs --tail 50 planet-geocoder
        throw "startup failed"
    }

    $status = (Invoke-WebRequest -Uri "http://127.0.0.1:$Port/status" -UseBasicParsing).Content
    Write-Host ""
    Write-Host $status
    Write-Host ""
    Write-Host "Console: http://localhost:$Port/"
    Write-Host "API doc: http://localhost:$Port/docs"
}
finally {
    Pop-Location
}
