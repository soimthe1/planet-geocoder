<#
.SYNOPSIS
    Vendor Python wheels so the image can be rebuilt with no package index.

.DESCRIPTION
    Downloads inside a Linux container rather than on the Windows host, because
    the wheels have to match the image's platform, not this machine's. Running
    `pip download` in Windows PowerShell would fetch win_amd64 wheels that the
    container cannot install.
#>
[CmdletBinding()]
param()

. "$PSScriptRoot\Common.ps1"

$repo = Get-RepoRoot
Push-Location $repo
try {
    Assert-Docker
    New-DirectoryIfMissing (Join-Path $repo 'wheelhouse') | Out-Null

    $mount = "$(ConvertTo-DockerPath $repo):/w"
    Write-Step "Downloading Linux wheels into .\wheelhouse"
    Invoke-Native docker run --rm -v $mount -w /w python:3.12-slim-bookworm `
        sh -c 'pip download --only-binary=:all: -r requirements.txt -d wheelhouse'

    $files = Get-ChildItem (Join-Path $repo 'wheelhouse') -File
    $mb = [math]::Round((($files | Measure-Object Length -Sum).Sum / 1MB), 1)
    Write-Step "wheelhouse populated: $($files.Count) files, $mb MB"
    Write-Host "The next 'docker build' picks these up automatically and runs with no index."
}
finally {
    Pop-Location
}
