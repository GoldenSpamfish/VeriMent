<#
.SYNOPSIS
  Idempotent 2-Phase Installer for WSL2 (Ubuntu 24.04) + Docker Desktop + Tier-2 Solver Container.

.DESCRIPTION
  Run in an Administrator PowerShell:
    cd C:\Users\RYAN-PERSONAL\Engineering\Environment
    powershell -ExecutionPolicy Bypass -File .\solvers\wsl_templates\setup_wsl_docker.ps1

  Phase 1 (Before Reboot):
    - Installs WSL2 + Ubuntu 24.04 (`wsl --install -d Ubuntu-24.04 --no-launch`)
    - Installs Docker Desktop via winget
    - Checks BIOS CPU virtualization (AMD SVM Mode / Intel VT-x) and tells you if a BIOS toggle is required.

  Phase 2 (After Reboot with SVM Mode Enabled):
    - Verifies VirtualizationFirmwareEnabled = True, WSL2 + Ubuntu 24.04, and Docker Engine
    - Builds `ag-env-tier2:latest` (OpenFOAM, CalculiX, Gmsh, CoolProp, pymavlink)
    - Runs `env-backends.exe` to confirm all backends are READY.
#>

$ErrorActionPreference = "Continue"
$envRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Host "[ERROR] Please run this script from an Administrator PowerShell window." -ForegroundColor Red
    Write-Host "Right-click Start -> Terminal (Admin), then run:" -ForegroundColor Yellow
    Write-Host "  cd `"$envRoot`"" -ForegroundColor Cyan
    Write-Host "  powershell -ExecutionPolicy Bypass -File .\solvers\wsl_templates\setup_wsl_docker.ps1" -ForegroundColor Cyan
    exit 1
}

Write-Host "`n=== 1. Checking Hardware Virtualization (BIOS SVM / VT-x) ===" -ForegroundColor Cyan
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
$cs = Get-CimInstance Win32_ComputerSystem
$virtBios = [bool]$cpu.VirtualizationFirmwareEnabled
$hvPresent = [bool]$cs.HypervisorPresent
Write-Host "  CPU                          : $($cpu.Name)"
Write-Host "  BIOS Virtualization Enabled  : $virtBios"
Write-Host "  Windows Hypervisor Active    : $hvPresent"

# Note: Once Hyper-V / WSL2 is active, VirtualizationFirmwareEnabled can report True OR HypervisorPresent=True.
$virtReady = $virtBios -or $hvPresent

Write-Host "`n=== 2. Installing / Checking WSL2 + Ubuntu 24.04 ===" -ForegroundColor Cyan
$wslDistros = (wsl.exe -l -q 2>&1 | Out-String) -replace "`0", ""
if ($wslDistros -match "Ubuntu") {
    Write-Host "  [OK] WSL Ubuntu already registered." -ForegroundColor Green
    wsl.exe --set-default-version 2 2>$null
} else {
    Write-Host "  Installing WSL2 + Ubuntu-24.04 (--no-launch)..." -ForegroundColor Yellow
    wsl.exe --install -d Ubuntu-24.04 --no-launch
}

Write-Host "`n=== 3. Installing / Checking Docker Desktop (WSL2 Backend) ===" -ForegroundColor Cyan
$dockerExe = "C:\Program Files\Docker\Docker\Docker Desktop.exe"
if ((Get-Command docker -ErrorAction SilentlyContinue) -or (Test-Path $dockerExe)) {
    Write-Host "  [OK] Docker Desktop is installed." -ForegroundColor Green
} else {
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget) {
        Write-Host "  Installing Docker Desktop via winget..." -ForegroundColor Yellow
        winget install -e --id Docker.DockerDesktop --accept-package-agreements --accept-source-agreements
    } else {
        Write-Host "  [ACTION] Download Docker Desktop from https://www.docker.com/products/docker-desktop/" -ForegroundColor Yellow
    }
}

if (-not $virtReady) {
    Write-Host "`n==================================================================" -ForegroundColor Yellow
    Write-Host " REBOOT + BIOS STEP REQUIRED (AMD Threadripper 3960X)" -ForegroundColor Yellow
    Write-Host "==================================================================" -ForegroundColor Yellow
    Write-Host " 1. Restart Windows."
    Write-Host " 2. Tap Del / F2 to enter BIOS Setup."
    Write-Host " 3. Enable:  Advanced -> CPU Configuration -> SVM Mode = [Enabled]"
    Write-Host "    (Optional: also set IOMMU = [Enabled] for clean virtualization)"
    Write-Host " 4. Save & Exit into Windows."
    Write-Host " 5. Open 'Ubuntu 24.04' once from Start to create your Linux user."
    Write-Host " 6. Launch 'Docker Desktop' once and wait for Engine Running."
    Write-Host " 7. Re-run this exact script to build the Tier-2 solver container!"
    Write-Host "==================================================================" -ForegroundColor Yellow
    exit 0
}

Write-Host "`n=== 4. Checking Docker Daemon & Building Tier-2 Container ===" -ForegroundColor Cyan
docker version --format "{{.Server.Version}}" 2>$null
if ($LASTEXITCODE -ne 0) {
    if (Test-Path $dockerExe) {
        Write-Host "  Starting Docker Desktop... Wait ~20s for Engine Running, then re-run this script." -ForegroundColor Yellow
        Start-Process $dockerExe
    } else {
        Write-Host "  Docker daemon is not running yet. Start Docker Desktop and re-run." -ForegroundColor Yellow
    }
    exit 0
}

Write-Host "  [OK] Docker Engine is live! Building ag-env-tier2:latest (OpenFOAM + CalculiX + Gmsh)..." -ForegroundColor Green
Set-Location $envRoot
docker build -f solvers\wsl_templates\Dockerfile.tier2 -t ag-env-tier2:latest .
if ($LASTEXITCODE -eq 0) {
    Write-Host "`n=== 5. Verifying Environment Backends ===" -ForegroundColor Cyan
    & "$envRoot\.venv\Scripts\env-backends.exe"
} else {
    Write-Host "[ERROR] Container build failed; inspect output above." -ForegroundColor Red
    exit 1
}
