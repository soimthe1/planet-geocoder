<#
.SYNOPSIS
    Planet-scale sharded build on a Windows host.

.DESCRIPTION
    Builds Geofabrik's continent extracts as independent shards, so a refresh
    can move one continent instead of the whole planet.

    Before starting a planet run on Windows, read the WSL2 notes in the README.
    The defaults Docker Desktop ships with -- roughly half your RAM and a
    virtual disk on C: -- will stop this build partway through, usually hours in.

.EXAMPLE
    .\Build-Planet.ps1 -Jobs 3 -Bundle
    .\Build-Planet.ps1 -Only europe,asia
#>
[CmdletBinding()]
param(
    [string[]]$Only     = @(),
    [string]$Mirror     = 'https://download.geofabrik.de',
    [string]$Image      = 'planet-geocoder',
    [string]$BaseTag    = '1.0',
    [int]$Jobs          = 2,
    [double]$Simplify   = 0.0005,
    [int]$VocabMinDf    = 2,
    [string]$IndexType  = 'sparse_file_array',
    [switch]$NoFilter,
    [switch]$Bundle
)

. "$PSScriptRoot\Common.ps1"

$AllRegions = @(
    'africa', 'asia', 'australia-oceania', 'central-america',
    'europe', 'north-america', 'south-america'
)
$regions = if ($Only.Count) { $Only } else { $AllRegions }

# Tags a gazetteer looks at. Dropping the rest before the Python builder sees
# it removes most of the work.
$KeepTags = @(
    'place', 'boundary=administrative', 'admin_level',
    'highway', 'name', 'name:*', 'addr:*',
    'amenity', 'shop', 'tourism', 'office', 'aeroway', 'military',
    'healthcare', 'leisure', 'historic', 'man_made', 'emergency',
    'craft', 'railway', 'public_transport', 'building'
)

$repo     = Get-RepoRoot
$dataDir  = New-DirectoryIfMissing (Join-Path $repo 'data')
$shardDir = New-DirectoryIfMissing (Join-Path $dataDir 'shards')
$distDir  = New-DirectoryIfMissing (Join-Path $repo 'dist')

Push-Location $repo
try {
    Assert-Docker
    Assert-Curl | Out-Null

    # A full planet run needs room for the extracts, the filtered copies and
    # the shards at once. Failing now beats failing in hour eleven.
    $needed = if ($Only.Count) { 80 } else { 500 }
    Assert-FreeSpace -Path $dataDir -RequiredGb $needed

    Write-Step "Regions: $($regions -join ', ')"
    Write-Note "shards -> $shardDir"

    docker image inspect "${Image}:${BaseTag}" 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Write-Step "Building base image"
        Invoke-Native docker build -t "${Image}:${BaseTag}" .
    }

    $dataMount  = "$(ConvertTo-DockerPath $dataDir):/data"
    $shardMount = "$(ConvertTo-DockerPath $shardDir):/shards"

    $work = {
        param($Region, $Mirror, $Image, $BaseTag, $DataDir, $DataMount,
              $ShardMount, $Simplify, $VocabMinDf, $IndexType, $Filter, $KeepTags, $CommonPath)

        . $CommonPath
        $slug     = $Region -replace '/', '-'
        $raw      = Join-Path $DataDir "$slug-latest.osm.pbf"
        $filtered = Join-Path $DataDir "$slug-geocode.osm.pbf"
        $input    = $raw

        if (-not (Test-Path -LiteralPath $raw)) {
            Write-Output "[$Region] downloading"
            Invoke-Download -Uri "$Mirror/$Region-latest.osm.pbf" -OutFile $raw
        } else {
            Write-Output "[$Region] extract already present, reusing"
        }

        if ($Filter) {
            Write-Output "[$Region] filtering to geocodable objects"
            # Not $args: that name is a reserved automatic variable and
            # silently misbehaves when splatted.
            $dockerArgs = @('run', '--rm', '-v', $DataMount, '--entrypoint', 'osmium',
                            "${Image}:${BaseTag}", 'tags-filter', '--overwrite',
                            '--no-progress', '-o', "/data/$(Split-Path $filtered -Leaf)",
                            "/data/$(Split-Path $raw -Leaf)") + $KeepTags
            Invoke-Native docker @dockerArgs
            $input = $filtered
            $before = [math]::Round((Get-Item $raw).Length / 1GB, 2)
            $after  = [math]::Round((Get-Item $filtered).Length / 1GB, 2)
            Write-Output "[$Region] $before GB -> $after GB"
        }

        Write-Output "[$Region] building shard"
        Invoke-Native docker run --rm -v $DataMount -v $ShardMount `
            "${Image}:${BaseTag}" build `
            --input "/data/$(Split-Path $input -Leaf)" `
            --output "/shards/$slug.sqlite" `
            --simplify $Simplify `
            --vocab-min-df $VocabMinDf `
            --index $IndexType

        Write-Output "[$Region] done"
    }

    Write-Step "Building $Jobs region(s) at a time"
    $queue = [System.Collections.Queue]::Synchronized((New-Object System.Collections.Queue))
    $regions | ForEach-Object { $queue.Enqueue($_) }
    $running = @()
    $failed  = @()

    while ($queue.Count -gt 0 -or $running.Count -gt 0) {
        while ($running.Count -lt $Jobs -and $queue.Count -gt 0) {
            $region = $queue.Dequeue()
            Write-Note "starting $region"
            $running += Start-Job -Name $region -ScriptBlock $work -ArgumentList @(
                $region, $Mirror, $Image, $BaseTag, $dataDir, $dataMount,
                $shardMount, $Simplify, $VocabMinDf, $IndexType,
                (-not $NoFilter), $KeepTags, "$PSScriptRoot\Common.ps1"
            )
        }

        $done = $running | Where-Object { $_.State -ne 'Running' }
        foreach ($job in $done) {
            Receive-Job -Job $job | ForEach-Object { Write-Host "  $_" }
            if ($job.State -eq 'Failed') {
                $failed += $job.Name
                Write-Host "  [$($job.Name)] FAILED" -ForegroundColor Red
            }
            Remove-Job -Job $job -Force
        }
        $running = @($running | Where-Object { $_.State -eq 'Running' })
        if ($running.Count -ge $Jobs -or ($queue.Count -eq 0 -and $running.Count)) {
            Start-Sleep -Seconds 5
        }
    }

    if ($failed.Count) {
        # Shards are independent, so a partial run is still useful: the ones
        # that succeeded are servable, and only the failures need rerunning.
        Write-Host ""
        Write-Host "Failed regions: $($failed -join ', ')" -ForegroundColor Red
        Write-Host "Rerun just those with:  .\Build-Planet.ps1 -Only $($failed -join ',')" -ForegroundColor Yellow
    }

    $shards = Get-ChildItem -LiteralPath $shardDir -Filter *.sqlite
    if (-not $shards) { throw "no shards were produced" }

    Write-Step "Shard summary"
    Invoke-Native docker run --rm -v $shardMount `
        "${Image}:${BaseTag}" selftest

    if ($Bundle) {
        # Fixed folder, cleared and rewritten every run -- one bundle, not one
        # per refresh.
        $out = New-DirectoryIfMissing (Join-Path $distDir 'geocoder-planet')
        Get-ChildItem -LiteralPath $out -File | Remove-Item -Force
        Write-Step "Exporting base image and shards to $out"

        $tar = Join-Path $out "$Image-$BaseTag.tar"
        Invoke-Native docker save -o $tar "${Image}:${BaseTag}"
        Compress-GZip -InFile $tar -OutFile "$tar.gz" -RemoveSource

        foreach ($shard in $shards) {
            Copy-Item -LiteralPath $shard.FullName -Destination $out -Force
        }
        Write-Sha256Sums -Directory $out

        $gb = [math]::Round(((Get-ChildItem -LiteralPath $out -File |
            Measure-Object Length -Sum).Sum / 1GB), 1)
        Write-Step "Bundle ready: $gb GB"
        Write-Host @"

On the far side:
    sha256sum -c SHA256SUMS
    gunzip -c $Image-$BaseTag.tar.gz | docker load
    mkdir -p /srv/geocoder/shards && cp *.sqlite /srv/geocoder/shards/
    docker run -d --name planet-geocoder -p 8080:8080 ``
      -v /srv/geocoder/shards:/shards ${Image}:${BaseTag}

To refresh one continent later, copy that single .sqlite in and either restart
or POST /admin/reload.

"@
    }

    Write-Step "Done"
    $total = [math]::Round((($shards | Measure-Object Length -Sum).Sum / 1GB), 1)
    Write-Host "$($shards.Count) shards, $total GB total"
}
finally {
    Get-Job | Where-Object { $_.State -eq 'Running' } | Stop-Job -PassThru | Remove-Job -Force
    Pop-Location
}
