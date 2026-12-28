# Veriment One-Command Collaborator Setup (Windows PowerShell)
# Usage:
#   .\scripts\setup.ps1                 # Install .venv + Veriment + probe backends
#   .\scripts\setup.ps1 -InstallPlugin  # Also install/update the Antigravity user plugin
param(
    [switch]$InstallPlugin,
    [switch]$WithPhysics,
    [switch]$WithDev,
    [switch]$NoWizard
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $RepoRoot

function Invoke-Checked {
    param(
        [Parameter(Mandatory = $true)][string]$Exe,
        [Parameter(ValueFromRemainingArguments = $true)][string[]]$ArgList
    )
    & $Exe @ArgList
    if ($LASTEXITCODE -ne 0) {
        throw "Command failed with exit code $LASTEXITCODE`: $Exe $($ArgList -join ' ')"
    }
}

Write-Host "`n=== Veriment Setup ($RepoRoot) ===" -ForegroundColor Cyan

# 1. Create virtual environment (prefer uv if available, else python -m venv)
$UvCmd = Get-Command uv -ErrorAction SilentlyContinue
if (-not $UvCmd -and (Test-Path "$env:USERPROFILE\.local\bin\uv.exe")) {
    $UvCmd = Get-Command "$env:USERPROFILE\.local\bin\uv.exe"
}

# Always include 'dev' by default (matching setup.sh), plus 'physics' if requested
$Extras = @("dev")
if ($WithPhysics) { $Extras += "physics" }
$PkgSpec = ".[$($Extras -join ',')]"

if ($UvCmd) {
    Write-Host "[1/3] Creating .venv & installing Veriment ($PkgSpec) via uv..."
    if (-not (Test-Path ".venv")) { Invoke-Checked $UvCmd.Source venv .venv }
    Invoke-Checked $UvCmd.Source pip install --python .venv\Scripts\python.exe -e $PkgSpec
} else {
    $PyCmd = Get-Command python -ErrorAction SilentlyContinue
    if (-not $PyCmd -or ($PyCmd.Source -like "*\WindowsApps\python.exe")) {
        throw "Real Python executable not found (avoiding Windows Store stub). Install Python 3.10+ or uv first."
    }
    Write-Host "[1/3] Creating .venv & installing Veriment ($PkgSpec) via python/pip..."
    if (-not (Test-Path ".venv")) { Invoke-Checked $PyCmd.Source -m venv .venv }
    Invoke-Checked .\.venv\Scripts\python.exe -m pip install --upgrade pip
    Invoke-Checked .\.venv\Scripts\python.exe -m pip install -e $PkgSpec
}

# 2. Optional: Install Antigravity plugin & keep .claude/skills in sync
if ($InstallPlugin) {
    $PluginParent = Join-Path $env:USERPROFILE ".gemini\config\plugins"
    New-Item -ItemType Directory -Force -Path $PluginParent | Out-Null
    Write-Host "[2/3] Syncing skills & installing Antigravity plugin -> $PluginParent\veriment"
    Invoke-Checked .\.venv\Scripts\python.exe .\scripts\sync_skills.py --install-plugin
    Write-Host "      Installed! Claude Code users automatically load CLAUDE.md + .claude/skills/." -ForegroundColor Green
} else {
    Write-Host "[2/3] Tip: Re-run with -InstallPlugin to install the global Antigravity plugin." -ForegroundColor DarkGray
    Write-Host "      Claude Code users automatically load CLAUDE.md and .claude/skills/ from this repo." -ForegroundColor DarkGray
}

# 3. Probe local backends & registered CAD adapters
Write-Host "[3/3] Probing local verification backends & CAD platform adapters..."
Invoke-Checked .\.venv\Scripts\env-backends.exe

Write-Host "`nDone! Activate the environment or run CLIs directly from .\.venv\Scripts\:" -ForegroundColor Green
Write-Host "  .\.venv\Scripts\env-setup.exe                  # Optional: Feature tour & personal preferences"
Write-Host "  .\.venv\Scripts\env-inventory.exe init ..\MyShopInventory"
Write-Host "  .\.venv\Scripts\env-init.exe ..\MyNewProject --name `"My Hardware Project`""
Write-Host "  .\.venv\Scripts\env-reqs.exe ..\MyNewProject\system.yaml"
Write-Host "  .\.venv\Scripts\env-grade.exe ..\MyNewProject\system.yaml --force --open`n"

$CfgFile = if ($env:VERIMENT_HOME) { Join-Path $env:VERIMENT_HOME "config.yaml" } else { Join-Path $env:USERPROFILE ".veriment\config.yaml" }
if (-not $NoWizard -and -not (Test-Path $CfgFile) -and [Environment]::UserInteractive) {
    $ans = Read-Host "First launch detected. Open Veriment Feature Tour & Preference Configurator now? [y/N]"
    if ($ans -match '^(y|yes)$') {
        Invoke-Checked .\.venv\Scripts\env-setup.exe
    }
}
