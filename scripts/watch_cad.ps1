<#
.SYNOPSIS
    Starts the Veriment / SolidCraft Onshape-style background save-watcher for any SolidCraft CAD folder.
.EXAMPLE
    .\scripts\watch_cad.ps1 -Path "..\MyProject\cad"
    .\scripts\watch_cad.ps1 -Path "..\MyProject\cad" -Background
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$Path,
    [double]$Interval = 1.5,
    [switch]$Recursive,
    [switch]$Background
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path -LiteralPath $Path -PathType Container)) {
    throw "CAD watch directory does not exist or is not a folder: $Path"
}
$ResolvedPath = (Resolve-Path -LiteralPath $Path).Path

$RepoRoot = Split-Path -Parent $PSScriptRoot
$PyCandidates = @(
    (Join-Path $RepoRoot ".venv\Scripts\python.exe"),
    "python"
)
$Python = $PyCandidates | Where-Object { $_ -eq "python" -or (Test-Path $_) } | Select-Object -First 1

$ArgsList = @("-m", "cad_adapters.solidcraft.engine.collab", "watch", $ResolvedPath, "--interval", "$Interval")
if ($Recursive) { $ArgsList += "--recursive" }

$env:PYTHONPATH = if ($env:PYTHONPATH) { "$RepoRoot;$env:PYTHONPATH" } else { $RepoRoot }

if ($Background) {
    $LogFile = Join-Path $ResolvedPath ".sc_history\watcher.log"
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $LogFile) | Out-Null
    # PowerShell 5.1 joins ArgumentList arrays without quoting spaces; quote explicitly.
    $QuotedArgs = ($ArgsList | ForEach-Object {
        if ($_ -match '[\s"]') { '"' + ($_ -replace '"', '\"') + '"' } else { $_ }
    }) -join ' '
    $proc = Start-Process -FilePath $Python -ArgumentList $QuotedArgs -WindowStyle Hidden -RedirectStandardOutput $LogFile -RedirectStandardError ($LogFile + ".err") -PassThru
    Write-Host "[Veriment / SolidCraft] Background save-watcher started (PID $($proc.Id)) on $ResolvedPath"
    Write-Host "  Log : $LogFile"
    Write-Host "  Stop: Stop-Process -Id $($proc.Id)"
} else {
    & $Python @ArgsList
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
