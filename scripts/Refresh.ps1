<#
.SYNOPSIS
    Refresh on a Windows build host.

.DESCRIPTION
    Downloads a regional OSM extract, builds the geocoding database, bakes it
    into an image, self-tests it, and exports a transfer bundle.

    The build container is Linux regardless of host, so the output bundle
    verifies with `sha256sum -c` on the far side even though it was produced
    on Windows.

.EXAMPLE
    .\Refresh.ps1
    .\Refresh.ps1 -Region asia/india
    .\Refresh.ps1 -Pbf D:\osm\monaco-latest.osm.pbf
#>
[CmdletBinding()]
param(
    [string]$Region    = 'europe/monaco',
    [string]$Pbf       = '',
    [string]$Mirror    = 'https://download.geofabrik.de',
    [string]$Image     = 'planet-geocoder',
    [string]$BaseTag   = '1.0',
    [double]$Simplify  = 0.0002,
    [switch]$SkipBundle
)

. "$PSScriptRoot\Common.ps1"

$repo    = Get-RepoRoot
$dataDir = New-DirectoryIfMissing (Join-Path $repo 'data')
$distDir = New-DirectoryIfMissing (Join-Path $repo 'dist')
# One fixed tag, always overwritten. No date/quarter tag: each run replaces
# the image and the bundle in place instead of piling up a new one.
$tag     = 'latest'

Push-Location $repo
try {
    Assert-Docker
    Assert-FreeSpace -Path $dataDir -RequiredGb 15

    # --- 1. get the extract ---------------------------------------------------
    if ($Pbf) {
        if (-not (Test-Path -LiteralPath $Pbf)) { throw "extract not found: $Pbf" }
        $pbfPath = (Resolve-Path -LiteralPath $Pbf).Path
        $local   = Join-Path $dataDir (Split-Path $pbfPath -Leaf)
        if ($pbfPath -ne $local) {
            Write-Step "Copying extract into data\"
            Copy-Item -LiteralPath $pbfPath -Destination $local -Force
        }
        $pbfPath = $local
    } else {
        $name    = "$(Split-Path $Region -Leaf)-latest.osm.pbf"
        $pbfPath = Join-Path $dataDir $name
        Write-Step "Downloading $Region from $Mirror"
        Invoke-Download -Uri "$Mirror/$Region-latest.osm.pbf" -OutFile $pbfPath

        Write-Step "Verifying checksum"
        $md5Url = "$Mirror/$Region-latest.osm.pbf.md5"
        try {
            $published = ((Invoke-WebRequest -Uri $md5Url -UseBasicParsing).Content -split '\s+')[0]
            $actual    = (Get-FileHash -LiteralPath $pbfPath -Algorithm MD5).Hash.ToLower()
            if ($actual -ne $published.ToLower()) {
                throw "checksum mismatch: expected $published, got $actual"
            }
            Write-Note "md5 ok"
        } catch [System.Net.WebException] {
            Write-Note "no published md5 for this region; skipping verification"
        }
    }

    $sizeGb = [math]::Round((Get-Item -LiteralPath $pbfPath).Length / 1GB, 2)
    Write-Step "Using extract $(Split-Path $pbfPath -Leaf) ($sizeGb GB)"

    # --- 2. base image --------------------------------------------------------
    Write-Step "Building base image ${Image}:${BaseTag}"
    Invoke-Native docker build -t "${Image}:${BaseTag}" .

    # --- 3. the database ------------------------------------------------------
    Write-Step "Building the geocoding database (this is the slow step)"
    $dataMount = "$(ConvertTo-DockerPath $dataDir):/data"
    Invoke-Native docker run --rm -v $dataMount "${Image}:${BaseTag}" `
        build --input "/data/$(Split-Path $pbfPath -Leaf)" `
              --output /data/geocode.sqlite `
              --simplify $Simplify

    $dbPath = Join-Path $dataDir 'geocode.sqlite'
    $dbGb   = [math]::Round((Get-Item -LiteralPath $dbPath).Length / 1GB, 2)
    Write-Note "database is $dbGb GB"

    # --- 4. bake the data in --------------------------------------------------
    Write-Step "Baking data into ${Image}:${tag}"
    $stamp = [DateTime]::UtcNow.ToString('yyyyMMdd')
    Invoke-Native docker build -f Dockerfile.bundled `
        --build-arg "BASE_IMAGE=${Image}:${BaseTag}" `
        --build-arg "DATA_LABEL=$Region@$stamp" `
        -t "${Image}:${tag}" .

    # --- 5. prove it works before it leaves this host --------------------------
    Write-Step "Self-test"
    Invoke-Native docker run --rm "${Image}:${tag}" selftest

    if ($SkipBundle) {
        Write-Step "Done (bundle skipped)"
        return
    }

    # --- 6. package for transfer -----------------------------------------------
    # Fixed folder, cleared and rewritten every run -- one bundle, not one per
    # refresh.
    $out = New-DirectoryIfMissing (Join-Path $distDir 'geocoder')
    Get-ChildItem -LiteralPath $out -File | Remove-Item -Force

    Write-Step "Exporting transfer bundle"
    $tar = Join-Path $out "$Image-$tag.tar"
    # Written to a file, then compressed. Never piped: see Compress-GZip.
    Invoke-Native docker save -o $tar "${Image}:${tag}"
    Compress-GZip -InFile $tar -OutFile "$tar.gz" -RemoveSource

    Copy-Item (Join-Path $repo 'scripts\Install.ps1')       -Destination $out
    # Same deployment files as .\scripts\dev.ps1 build ships (see FIRST_DEPLOYMENT.md).
    foreach ($f in 'docker-compose.prod.yaml', '.env.prod.example', 'FIRST_DEPLOYMENT.md') {
        Copy-Item (Join-Path $repo $f) -Destination $out
    }
    Copy-Item (Join-Path $repo 'config\*') -Destination (New-DirectoryIfMissing (Join-Path $out 'config')) -Recurse -Force

    # The manifest is produced inside the container so it reads the database
    # with the same code that will serve it.
    $manifest = docker run --rm -v $dataMount "${Image}:${BaseTag}" `
        python -c @"
import json, os, sqlite3, time
db = '/data/geocode.sqlite'
meta = dict(sqlite3.connect(f'file:{db}?mode=ro', uri=True).execute('SELECT key, value FROM meta'))
print(json.dumps({
    'generated_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
    'built_on': 'windows',
    'database_bytes': os.path.getsize(db),
    'data': meta,
}, indent=2))
"@
    if ($LASTEXITCODE -ne 0) { throw "manifest generation failed" }
    [System.IO.File]::WriteAllText(
        (Join-Path $out 'manifest.json'),
        ($manifest -join "`n") + "`n",
        (New-Object System.Text.UTF8Encoding($false)))

    Write-Sha256Sums -Directory $out

    Write-Step "Done"
    $bundleGb = [math]::Round(((Get-ChildItem -LiteralPath $out -File |
        Measure-Object Length -Sum).Sum / 1GB), 2)
    Write-Host @"

Bundle:   $out
Size:     $bundleGb GB

Copy that folder across, then on the far side:

    .\Install.ps1

"@
}
finally {
    Pop-Location
}
