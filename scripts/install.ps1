<#
.SYNOPSIS
  Install the TargetHub server on Windows. The installer checks the required host dependencies,
  installs Docker Desktop when it is missing, verifies Docker Compose v2, generates .env with
  random secrets and starts the stack.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -Port 8000
.EXAMPLE
  .\scripts\install.ps1 -Image ghcr.io/omkar-motaghare/targethub:0.2.0 -Url http://<scrubbed-url-domain>

.NOTES
  Run from an elevated PowerShell session if Docker Desktop is not already installed. An existing
  .env is reused as-is (re-running just restarts the stack); -Force regenerates secrets and keeps
  the old file as .env.bak. Agents (Raspberry Pi, Linux, Windows) are installed separately from
  Admin -> Agents in the web UI.
#>
[CmdletBinding()]
param(
    [string]$Project = 'targethub',
    [int]$Port = 8000,
    [string]$Bind = '0.0.0.0',
    [string]$Url = '',
    [string]$Domain = '',
    [string]$Image = '',
    [switch]$NoStart,
    [switch]$Force,
    [switch]$SkipDependencyInstall
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Fail([string]$Message) {
    Write-Error "install.ps1: $Message" -ErrorAction Continue
    exit 1
}

function Test-IsAdministrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Update-ProcessPath {
    $machinePath = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = @($machinePath, $userPath) -join [IO.Path]::PathSeparator
}

function Test-DockerCli {
    return [bool](Get-Command docker -ErrorAction SilentlyContinue)
}

function Test-DockerEngine {
    if (-not (Test-DockerCli)) { return $false }
    & docker info *> $null
    return $LASTEXITCODE -eq 0
}

function Start-DockerDesktop {
    $desktopCandidates = @(
        (Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'Docker\Docker\Docker Desktop.exe')
    ) | Where-Object { $_ -and (Test-Path $_) }

    if (-not $desktopCandidates) {
        return $false
    }

    if (-not (Get-Process -Name 'Docker Desktop' -ErrorAction SilentlyContinue)) {
        Write-Host 'Starting Docker Desktop...'
        Start-Process -FilePath $desktopCandidates[0] | Out-Null
    }
    return $true
}

function Wait-DockerEngine([int]$TimeoutSeconds = 300) {
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    Write-Host "Waiting for the Docker engine (up to $TimeoutSeconds seconds)..."
    do {
        Update-ProcessPath
        if (Test-DockerEngine) { return $true }
        Start-Sleep -Seconds 5
    } while ((Get-Date) -lt $deadline)
    return $false
}

function Install-DockerDesktop {
    if (-not (Test-IsAdministrator)) {
        Fail 'Docker Desktop is missing. Re-run this command from PowerShell opened with Run as administrator so the installer can install it.'
    }

    if ($SkipDependencyInstall) {
        Fail 'Docker Desktop is missing and -SkipDependencyInstall was specified.'
    }

    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget) {
        Write-Host 'Docker Desktop is not installed. Installing it with Windows Package Manager...'
        & winget install --id Docker.DockerDesktop --exact --silent --accept-package-agreements --accept-source-agreements --disable-interactivity
        if ($LASTEXITCODE -ne 0) {
            Fail "winget could not install Docker Desktop (exit code $LASTEXITCODE). Check the output above, restart Windows if requested, then run this installer again."
        }
    } else {
        Write-Host 'Windows Package Manager is unavailable. Downloading the official Docker Desktop installer...'
        $architecture = [Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString().ToLowerInvariant()
        $installerArch = if ($architecture -eq 'arm64') { 'arm64' } else { 'amd64' }
        $installerUrl = "https://<scrubbed-url-domain>/win/main/$installerArch/Docker%20Desktop%20Installer.exe"
        $installerPath = Join-Path $env:TEMP 'DockerDesktopInstaller.exe'
        try {
            Invoke-WebRequest -UseBasicParsing -Uri $installerUrl -OutFile $installerPath
            $process = Start-Process -FilePath $installerPath -ArgumentList 'install', '--quiet', '--accept-license', '--backend=wsl-2' -Wait -PassThru
            if ($process.ExitCode -ne 0) {
                Fail "Docker Desktop installer failed with exit code $($process.ExitCode)."
            }
        } finally {
            Remove-Item $installerPath -Force -ErrorAction SilentlyContinue
        }
    }

    Update-ProcessPath
    if (-not (Test-DockerCli)) {
        $dockerBin = Join-Path $env:ProgramFiles 'Docker\Docker\resources\bin'
        if (Test-Path $dockerBin) { $env:Path = "$dockerBin$([IO.Path]::PathSeparator)$env:Path" }
    }

    if (-not (Test-DockerCli)) {
        Fail 'Docker Desktop installation completed, but docker.exe is not available yet. Restart Windows, then run this installer again.'
    }
}

function Ensure-Docker {
    if (-not (Test-DockerCli)) {
        Install-DockerDesktop
    } else {
        Write-Host 'Docker CLI found.'
    }

    & docker compose version *> $null
    if ($LASTEXITCODE -ne 0) {
        Fail 'Docker is installed, but Docker Compose v2 is unavailable. Update Docker Desktop and run this installer again.'
    }
    Write-Host 'Docker Compose v2 verified.'

    if (-not (Test-DockerEngine)) {
        if (-not (Start-DockerDesktop)) {
            Fail 'Docker CLI is installed, but the engine is not running and Docker Desktop could not be located.'
        }
        if (-not (Wait-DockerEngine 300)) {
            Fail 'Docker Desktop did not become ready within 5 minutes. Open Docker Desktop, complete any WSL 2 or restart prompt, then run this installer again.'
        }
    }
    Write-Host 'Docker engine verified.'
}

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$EnvFile = Join-Path $Root '.env'

if ($Project -notmatch '^[a-z0-9][a-z0-9_-]*$') { Fail '-Project must be lowercase letters, digits, - or _' }
if ($Port -lt 1 -or $Port -gt 65535) { Fail '-Port must be 1-65535' }

Ensure-Docker

function New-RandomHex([int]$Bytes) {
    $buffer = New-Object byte[] $Bytes
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($buffer) } finally { $rng.Dispose() }
    return -join ($buffer | ForEach-Object { $_.ToString('x2') })
}

function Write-EnvFile([string[]]$Lines) {
    $text = ($Lines -join "`n") + "`n"
    [System.IO.File]::WriteAllText($EnvFile, $text, (New-Object System.Text.UTF8Encoding($false)))
    if ($env:OS -eq 'Windows_NT') {
        & icacls $EnvFile /inheritance:r /grant:r "$($env:USERNAME):(F)" '*S-1-5-32-544:(F)' '*S-1-5-18:(F)' *> $null
    } else {
        & chmod 600 $EnvFile
    }
}

function Get-EnvValue([string]$Name) {
    if (-not (Test-Path $EnvFile)) { return '' }
    $line = Get-Content $EnvFile | Where-Object { $_ -match "^$([regex]::Escape($Name))=" } | Select-Object -Last 1
    if ($line) { return $line.Substring($Name.Length + 1).Trim() }
    return ''
}

if ((Test-Path $EnvFile) -and -not $Force) {
    Write-Host 'Reusing existing .env (use -Force to regenerate).'
} else {
    if (Test-Path $EnvFile) {
        Copy-Item $EnvFile "$EnvFile.bak" -Force
        Write-Host 'Existing .env saved as .env.bak'
    }
    if ($Domain) {
        if (-not $Url) { $Url = "<scrubbed-url-domain>" }
        $Bind = '127.0.0.1'
    } elseif (-not $Url) {
        $hostName = if ($Bind -ne '0.0.0.0') { $Bind } else { [System.Net.Dns]::GetHostName() }
        $Url = "<scrubbed-url-domain>"
    }
    $lines = @(
        "# Generated by scripts/install.ps1 on $((Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')). Keep private.",
        "COMPOSE_PROJECT_NAME=$Project",
        "TARGETHUB_BIND=$Bind",
        "TARGETHUB_PORT=$Port"
    )
    if ($Domain) {
        $sep = [System.IO.Path]::PathSeparator
        $lines += "COMPOSE_FILE=docker-compose.yml${sep}docker-compose.tls.yml"
        $lines += "TARGETHUB_DOMAIN=$Domain"
    }
    $lines += @(
        "TARGETHUB_PUBLIC_URL=$Url",
        "SECRET_KEY=$(New-RandomHex 32)",
        "POSTGRES_PASSWORD=$(New-RandomHex 24)",
        "ADMIN_BOOTSTRAP_TOKEN=$(New-RandomHex 16)",
        "METRICS_TOKEN=$(New-RandomHex 16)",
        'LOG_LEVEL=INFO',
        'API_WORKERS=2'
    )
    if ($Image) { $lines += "TARGETHUB_IMAGE=$Image" }
    Write-EnvFile $lines
    Write-Host 'Wrote .env with freshly generated secrets.'
}

if ($Image -and (Get-EnvValue 'TARGETHUB_IMAGE') -ne $Image) {
    $kept = @(Get-Content $EnvFile | Where-Object { $_ -notmatch '^TARGETHUB_IMAGE=' })
    Write-EnvFile ($kept + "TARGETHUB_IMAGE=$Image")
}
$Image = Get-EnvValue 'TARGETHUB_IMAGE'

if ($NoStart) {
    Write-Host 'Skipping start (-NoStart). Run: docker compose up -d --build --wait'
    exit 0
}

if ($Image -and $Image -ne 'targethub:local') {
    Write-Host "Pulling $Image and starting TargetHub..."
    & docker compose pull
    if ($LASTEXITCODE -ne 0) { Fail "could not pull $Image (check the tag and registry access)" }
    $upArgs = @('--no-build')
} else {
    Write-Host 'Building and starting TargetHub (first build takes a few minutes)...'
    $upArgs = @('--build')
}
& docker compose up -d @upArgs --wait --wait-timeout 300
if ($LASTEXITCODE -ne 0) {
    & docker compose ps
    & docker compose logs --tail=60
    Fail 'stack did not become healthy'
}

$publicUrl = Get-EnvValue 'TARGETHUB_PUBLIC_URL'
Write-Host ''
Write-Host "TargetHub is running: $publicUrl/app"
$setupRequired = $false
try {
    $status = Invoke-RestMethod -UseBasicParsing -TimeoutSec 5 "<scrubbed-url-domain>(Get-EnvValue 'TARGETHUB_PORT')/api/v1/auth/setup-status"
    $setupRequired = [bool]$status.setup_required
} catch { $setupRequired = [bool]$Domain }
if ($setupRequired) {
    Write-Host 'First run: open the URL above and create the admin account with this bootstrap token:'
    Write-Host "  $(Get-EnvValue 'ADMIN_BOOTSTRAP_TOKEN')"
}
Write-Host "Secrets live in $EnvFile (readable by you and Administrators only)."
Write-Host 'Back up the database: docker compose exec db pg_dump -U targethub targethub > backup.sql'
