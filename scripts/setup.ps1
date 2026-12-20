# VeriMent One-Command Collaborator Setup (Windows PowerShell)
# Usage:
#   .\scripts\setup.ps1                 # Install .venv + VeriMent + probe backends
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

Write-Host "`n=== VeriMent Setup ($RepoRoot) ===" -ForegroundColor Cyan

# 1. Create virtual environment (prefer uv if available, else python -m venv)
$UvCmd = Get-Command uv -ErrorAction SilentlyContinue
if (-not $UvCmd -and (Test-Path "$env:USERPROFILE\.local\bin\uv.exe")) {
    $UvCmd = Get-Command "$env:USERPROFILE\.local\bin\uv.exe"
}

$Extras = @()
if ($WithDev)     { $Extras += "dev" }
if ($WithPhysics) { $Extras += "physics" }
$PkgSpec = if ($Extras.Count -gt 0) { ".[$($Extras -join ',')]" } else { ".[dev]" }

if ($UvCmd) {
    Write-Host "[1/3] Creating .venv & installing VeriMent ($PkgSpec) via uv..."
    if (-not (Test-Path ".venv")) { & $UvCmd.Source venv .venv }
    & $UvCmd.Source pip install --python .venv\Scripts\python.exe -e $PkgSpec
} else {
    Write-Host "[1/3] Creating .venv & installing VeriMent ($PkgSpec) via python/pip..."
    if (-not (Test-Path ".venv")) { python -m venv .venv }
    & .\.venv\Scripts\python.exe -m pip install --upgrade pip
    & .\.venv\Scripts\python.exe -m pip install -e $PkgSpec
}

# 2. Optional: Install Antigravity plugin (Claude Code picks up CLAUDE.md + .claude/skills automatically!)
if ($InstallPlugin) {
    $PluginDst = Join-Path $env:USERPROFILE ".gemini\config\plugins\veriment"
    Write-Host "[2/3] Installing Antigravity plugin -> $PluginDst"
    if (Test-Path $PluginDst) { Remove-Item -Recurse -Force $PluginDst }
    Copy-Item -Recurse -Force (Join-Path $RepoRoot "plugin") $PluginDst
    Write-Host "      Installed! Claude Code users automatically load CLAUDE.md + .claude/skills/." -ForegroundColor Green
} else {
    Write-Host "[2/3] Tip: Re-run with -InstallPlugin to install the global Antigravity plugin." -ForegroundColor DarkGray
    Write-Host "      Claude Code users automatically load CLAUDE.md and .claude/skills/ from this repo." -ForegroundColor DarkGray
}

# 3. Probe local backends & registered CAD adapters
Write-Host "[3/3] Probing local verification backends & CAD platform adapters..."
& .\.venv\Scripts\env-backends.exe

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
        & .\.venv\Scripts\env-setup.exe
    }
}
