<#
.SYNOPSIS
    Shared helpers for the Windows build scripts.

.DESCRIPTION
    Dot-source this from the other scripts:  . "$PSScriptRoot\Common.ps1"

    Everything here exists because PowerShell differs from bash in ways that
    quietly corrupt build artefacts rather than failing loudly:

      * A native command that fails does not stop the script. Every docker and
        curl call has to check $LASTEXITCODE.
      * The PowerShell pipeline carries objects, not bytes. Piping `docker save`
        into a compressor produces a tarball that will not load, and you find
        out on the far side of the air gap. Everything here writes to a file
        and compresses it separately.
      * `curl` is an alias for Invoke-WebRequest in Windows PowerShell 5.1,
        which buffers the whole response in memory. On an 87 GB planet file
        that is not a slow download, it is an out-of-memory crash.
#>

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Write-Step {
    param([Parameter(Mandatory)][string]$Message)
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Write-Note {
    param([Parameter(Mandatory)][string]$Message)
    Write-Host "    $Message" -ForegroundColor DarkGray
}

function Invoke-Native {
    <#  Run a native executable and stop the script if it fails.

        Deliberately declares NO parameters at all, not even for the command
        name -- everything is read from the automatic $args variable instead.
        PowerShell's parameter binder treats any "-something" token in the
        call as a candidate named-parameter match against every parameter a
        function declares, including (for an advanced function -- which this
        becomes the moment any parameter carries a [Parameter()] attribute,
        with no need for an explicit [CmdletBinding()]) the automatic common
        parameters: -Verbose, -Debug, -ErrorAction, -WarningAction, and so on.
        A bare docker/curl flag that happens to prefix-match one of those is
        silently swallowed (-v binds to -Verbose, -d to -Debug) or, where the
        match is ambiguous (-p, -e, -o, -i, -w each collide with two
        candidates), the call fails outright with "parameter name '...' is
        ambiguous". Either way the argument list the native command actually
        receives is corrupted or short one token, and the failure surfaces
        far from the cause -- e.g. docker trying to parse a bind-mount path
        as an image reference because "-v" vanished and its value shifted
        into the image-name position. A function with no declared parameters
        (and no [CmdletBinding()]) gets none of this: there is nothing left
        for the binder to match against, so every token -- however many
        leading dashes it has -- reaches the native command exactly as
        written. #>
    if (-not $args.Count) { throw "Invoke-Native: no command given" }
    $cmd  = $args[0]
    $rest = if ($args.Count -gt 1) { $args[1..($args.Count - 1)] } else { @() }
    & $cmd @rest
    if ($LASTEXITCODE -ne 0) {
        throw "$cmd exited with code $LASTEXITCODE"
    }
}

function ConvertTo-DockerPath {
    <#  C:\Users\me\data  ->  C:/Users/me/data
        Docker Desktop accepts both, but forward slashes survive being
        embedded in a -v argument without any backslash-escaping surprises. #>
    param([Parameter(Mandatory)][string]$Path)
    $full = (Resolve-Path -LiteralPath $Path).Path
    return $full -replace '\\', '/'
}

function New-DirectoryIfMissing {
    param([Parameter(Mandatory)][string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        New-Item -ItemType Directory -Path $Path -Force | Out-Null
    }
    return $Path
}

function Assert-Docker {
    <#  Confirm Docker is running and pointed at Linux containers.
        Windows container mode is the single most common reason a build here
        fails with an error that mentions neither Windows nor containers. #>
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw "docker was not found on PATH. Install Docker Desktop and reopen this shell."
    }
    $os = (& docker version --format '{{.Server.Os}}' 2>$null)
    if ($LASTEXITCODE -ne 0) {
        throw "Docker is installed but not responding. Start Docker Desktop and try again."
    }
    if ($os -and $os.Trim() -ne 'linux') {
        throw "Docker is in $($os.Trim()) container mode. Right-click the Docker tray icon and choose 'Switch to Linux containers'."
    }
}

function Assert-Curl {
    <#  Return the real curl.exe, never the PowerShell alias.  #>
    $curl = Get-Command curl.exe -ErrorAction SilentlyContinue
    if (-not $curl) {
        throw "curl.exe was not found. It ships with Windows 10 1803 and later; on older builds, download the extract manually and pass -Pbf."
    }
    return $curl.Source
}

function Get-DiskFreeGb {
    param([Parameter(Mandatory)][string]$Path)
    $root = [System.IO.Path]::GetPathRoot((Resolve-Path -LiteralPath $Path).Path)
    $drive = Get-PSDrive -Name $root.TrimEnd(':', '\') -ErrorAction SilentlyContinue
    if (-not $drive) { return $null }
    return [math]::Round($drive.Free / 1GB, 1)
}

function Assert-FreeSpace {
    param(
        [Parameter(Mandatory)][string]$Path,
        [Parameter(Mandatory)][double]$RequiredGb
    )
    $free = Get-DiskFreeGb -Path $Path
    if ($null -eq $free) { return }
    Write-Note "$free GB free on $((Resolve-Path -LiteralPath $Path).Path)"
    if ($free -lt $RequiredGb) {
        throw "Need roughly $RequiredGb GB free for this build; $free GB available. Note that the WSL2 virtual disk grows on the drive holding Docker Desktop's data, which may not be this one."
    }
}

function Invoke-Download {
    <#  Stream a large file to disk with the real curl.exe.  #>
    param(
        [Parameter(Mandatory)][string]$Uri,
        [Parameter(Mandatory)][string]$OutFile
    )
    $curl = Assert-Curl
    $temp = "$OutFile.partial"
    if (Test-Path -LiteralPath $temp) { Remove-Item -LiteralPath $temp -Force }
    # -C - resumes an interrupted transfer, which matters at planet scale.
    Invoke-Native $curl '-fL' '--progress-bar' '-C' '-' '-o' $temp $Uri
    Move-Item -LiteralPath $temp -Destination $OutFile -Force
}

function Compress-GZip {
    <#  Compress a file with .NET streams.

        Deliberately not `docker save | gzip`: the PowerShell pipeline would
        re-encode the bytes as text and produce an archive that fails to load
        after it has already crossed the air gap. Also not Compress-Archive,
        which produces a zip that the Linux side cannot gunzip.  #>
    param(
        [Parameter(Mandatory)][string]$InFile,
        [Parameter(Mandatory)][string]$OutFile,
        [switch]$RemoveSource
    )
    $input  = [System.IO.File]::OpenRead((Resolve-Path -LiteralPath $InFile).Path)
    try {
        $output = [System.IO.File]::Create($OutFile)
        try {
            $gzip = New-Object System.IO.Compression.GZipStream(
                $output, [System.IO.Compression.CompressionLevel]::Fastest)
            try   { $input.CopyTo($gzip, 1MB) }
            finally { $gzip.Dispose() }
        } finally { $output.Dispose() }
    } finally { $input.Dispose() }

    if ($RemoveSource) { Remove-Item -LiteralPath $InFile -Force }
}

function Write-Sha256Sums {
    <#  Write a SHA256SUMS file in the exact format `sha256sum -c` expects:
        lowercase hash, two spaces, then ./name. This is what lets the
        air-gapped side verify with standard Linux tooling regardless of the
        fact that a Windows box produced it.  #>
    param([Parameter(Mandatory)][string]$Directory)

    $target = Join-Path $Directory 'SHA256SUMS'
    if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Force }

    $lines = Get-ChildItem -LiteralPath $Directory -File |
        Where-Object { $_.Name -ne 'SHA256SUMS' } |
        Sort-Object Name |
        ForEach-Object {
            $hash = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLower()
            "$hash  ./$($_.Name)"
        }

    # LF endings and no BOM, or sha256sum on the far side rejects every line.
    $text = ($lines -join "`n") + "`n"
    [System.IO.File]::WriteAllText($target, $text, (New-Object System.Text.UTF8Encoding($false)))
    Write-Note "wrote $target ($($lines.Count) entries)"
}

function Test-Sha256Sums {
    param([Parameter(Mandatory)][string]$Directory)

    $target = Join-Path $Directory 'SHA256SUMS'
    if (-not (Test-Path -LiteralPath $target)) {
        Write-Note "no SHA256SUMS present, skipping verification"
        return $true
    }
    $ok = $true
    foreach ($line in Get-Content -LiteralPath $target) {
        if ($line -notmatch '^([0-9a-f]{64})\s+\.?/?(.+)$') { continue }
        $expected = $Matches[1]
        $name     = $Matches[2].Trim()
        $file     = Join-Path $Directory $name
        if (-not (Test-Path -LiteralPath $file)) {
            Write-Host "  MISSING  $name" -ForegroundColor Red; $ok = $false; continue
        }
        $actual = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLower()
        if ($actual -eq $expected) {
            Write-Host "  ok       $name" -ForegroundColor DarkGreen
        } else {
            Write-Host "  FAILED   $name" -ForegroundColor Red; $ok = $false
        }
    }
    return $ok
}

function Get-RepoRoot {
    # scripts\ sits directly under the repo root now (no scripts\windows\
    # subfolder), so this is one level up, not two.
    return (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
}
