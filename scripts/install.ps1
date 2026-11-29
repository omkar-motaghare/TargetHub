<#
.SYNOPSIS
  One-command TargetHub server setup for Windows.
.DESCRIPTION
  Elevates through UAC, installs and starts Docker Desktop when required, verifies Docker
  Compose, normalizes Linux shell scripts, generates secure configuration, starts the stack,
  and verifies API health.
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
    [switch]$SkipDependencyInstall,
    [switch]$NoAutoElevate
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Fail([string]$Message) {
    Write-Error "install.ps1: $Message" -ErrorAction Continue
    exit 1
}

function Test-IsAdministrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Restart-Elevated {
    if (Test-IsAdministrator) { return }
    if ($NoAutoElevate) { Fail 'Administrator privileges are required.' }
    Write-Host 'Requesting administrator privileges through Windows UAC...'
    $arguments = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`")
    foreach ($entry in $PSBoundParameters.GetEnumerator()) {
        if ($entry.Key -eq 'NoAutoElevate') { continue }
        if ($entry.Value -is [Management.Automation.SwitchParameter]) {
            if ($entry.Value.IsPresent) { $arguments += "-$($entry.Key)" }
        } else {
            $arguments += "-$($entry.Key)"
            $arguments += "`"$($entry.Value)`""
        }
    }
    try {
        $process = Start-Process powershell.exe -Verb RunAs -ArgumentList $arguments -Wait -PassThru
        exit $process.ExitCode
    } catch {
        Fail 'Elevation was cancelled or failed.'
    }
}

function Update-ProcessPath {
    $machinePath = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = @($machinePath, $userPath) -join [IO.Path]::PathSeparator
    $dockerBin = Join-Path $env:ProgramFiles 'Docker\Docker\resources\bin'
    if ((Test-Path $dockerBin) -and $env:Path -notlike "*$dockerBin*") {
        $env:Path = "$dockerBin$([IO.Path]::PathSeparator)$env:Path"
    }
}

function Test-DockerCli { return [bool](Get-Command docker -ErrorAction SilentlyContinue) }

function Invoke-NativeQuietly([scriptblock]$Command) {
    $oldPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        & $Command *> $null
        return $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $oldPreference
    }
}

function Test-DockerEngine {
    if (-not (Test-DockerCli)) { return $false }
    return (Invoke-NativeQuietly { docker info }) -eq 0
}

function Start-DockerDesktop {
    $candidate = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
    if (-not (Test-Path $candidate)) { return $false }
    if (-not (Get-Process -Name 'Docker Desktop' -ErrorAction SilentlyContinue)) {
        Write-Host 'Starting Docker Desktop...'
        Start-Process -FilePath $candidate | Out-Null
    }
    return $true
}

function Wait-DockerEngine([int]$TimeoutSeconds = 300) {
    Write-Host "Waiting for the Docker engine (up to $TimeoutSeconds seconds)..."
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do {
        Update-ProcessPath
        if (Test-DockerEngine) { return $true }
        Start-Sleep -Seconds 5
    } while ((Get-Date) -lt $deadline)
    return $false
}

function Install-DockerDesktop {
    if ($SkipDependencyInstall) { Fail 'Docker Desktop is missing and -SkipDependencyInstall was specified.' }
    if (-not (Test-IsAdministrator)) { Fail 'Administrator privileges are required to install Docker Desktop.' }
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Write-Host 'Docker Desktop is not installed. Installing it with Windows Package Manager...'
        & winget install --id Docker.DockerDesktop --exact --silent --accept-package-agreements --accept-source-agreements --disable-interactivity
        if ($LASTEXITCODE -ne 0) { Fail "winget failed with exit code $LASTEXITCODE." }
    } else {
        $architecture = if ([Runtime.InteropServices.RuntimeInformation]::OSArchitecture -eq 'Arm64') { 'arm64' } else { 'amd64' }
        $installerPath = Join-Path $env:TEMP 'DockerDesktopInstaller.exe'
        try {
            Write-Host 'Downloading the official Docker Desktop installer...'
            Invoke-WebRequest -UseBasicParsing -Uri "https://<scrubbed-url-domain>/win/main/$architecture/Docker%20Desktop%20Installer.exe" -OutFile $installerPath
            $process = Start-Process $installerPath -ArgumentList 'install','--quiet','--accept-license','--backend=wsl-2' -Wait -PassThru
            if ($process.ExitCode -ne 0) { Fail "Docker Desktop installer failed with exit code $($process.ExitCode)." }
        } finally {
            Remove-Item $installerPath -Force -ErrorAction SilentlyContinue
        }
    }
    Update-ProcessPath
    if (-not (Test-DockerCli)) { Fail 'Docker was installed, but Windows must be restarted. Restart and run the same command again.' }
}

function Ensure-Docker {
    Update-ProcessPath
    if (-not (Test-DockerCli)) { Install-DockerDesktop } else { Write-Host 'Docker CLI found.' }
    if ((Invoke-NativeQuietly { docker compose version }) -ne 0) { Fail 'Docker Compose v2 is unavailable.' }
    Write-Host 'Docker Compose v2 verified.'
    if (-not (Test-DockerEngine)) {
        if (-not (Start-DockerDesktop)) { Fail 'Docker Desktop could not be located.' }
        if (-not (Wait-DockerEngine 300)) {
            Fail 'Docker did not become ready. Complete any WSL 2, license, or restart prompt and run the same command again.'
        }
    }
    Write-Host 'Docker engine verified.'
}

function Convert-ShellScriptsToLf([string]$RepositoryRoot) {
    $utf8NoBom = [Text.UTF8Encoding]::new($false)
    $changed = 0
    Get-ChildItem -Path $RepositoryRoot -Recurse -File -Filter '*.sh' |
        Where-Object { $_.FullName -notmatch '[\\/](\.git|node_modules|\.venv)[\\/]' } |
        ForEach-Object {
            $text = [IO.File]::ReadAllText($_.FullName)
            $normalized = $text.Replace("`r`n", "`n").Replace("`r", "`n")
            if ($normalized -cne $text) {
                [IO.File]::WriteAllText($_.FullName, $normalized, $utf8NoBom)
                $changed++
            }
        }
    if ($changed -gt 0) { Write-Host "Normalized LF endings in $changed shell script(s)." }
}

function New-RandomHex([int]$Bytes) {
    $buffer = [byte[]]::new($Bytes)
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($buffer) } finally { $rng.Dispose() }
    return -join ($buffer | ForEach-Object { $_.ToString('x2') })
}

function Write-EnvFile([string[]]$Lines) {
    [IO.File]::WriteAllText($script:EnvFile, (($Lines -join "`n") + "`n"), [Text.UTF8Encoding]::new($false))
    & icacls $script:EnvFile /inheritance:r /grant:r "$($env:USERNAME):(F)" '*S-1-5-32-544:(F)' '*S-1-5-18:(F)' *> $null
}

function Get-EnvValue([string]$Name) {
    if (-not (Test-Path $script:EnvFile)) { return '' }
    $line = Get-Content $script:EnvFile | Where-Object { $_ -match "^$([regex]::Escape($Name))=" } | Select-Object -Last 1
    if ($line) { return $line.Substring($Name.Length + 1).Trim() }
    return ''
}

Restart-Elevated
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$EnvFile = Join-Path $Root '.env'

if ($Project -notmatch '^[a-z0-9][a-z0-9_-]*$') { Fail 'Invalid -Project value.' }
if ($Port -lt 1 -or $Port -gt 65535) { Fail 'Invalid -Port value.' }

Ensure-Docker
Convert-ShellScriptsToLf $Root

if ((Test-Path $EnvFile) -and -not $Force) {
    Write-Host 'Reusing existing .env.'
} else {
    if (Test-Path $EnvFile) { Copy-Item $EnvFile "$EnvFile.bak" -Force }
    if ($Domain) {
        if (-not $Url) { $Url = "<scrubbed-url-domain>" }
        $Bind = '127.0.0.1'
    } elseif (-not $Url) {
        $hostName = if ($Bind -ne '0.0.0.0') { $Bind } else { [Net.Dns]::GetHostName() }
        $Url = "<scrubbed-url-domain>"
    }
    $lines = @(
        "COMPOSE_PROJECT_NAME=$Project",
        "TARGETHUB_BIND=$Bind",
        "TARGETHUB_PORT=$Port",
        "TARGETHUB_PUBLIC_URL=$Url",
        "SECRET_KEY=$(New-RandomHex 32)",
        "POSTGRES_PASSWORD=$(New-RandomHex 24)",
        "ADMIN_BOOTSTRAP_TOKEN=$(New-RandomHex 16)",
        "METRICS_TOKEN=$(New-RandomHex 16)",
        'LOG_LEVEL=INFO',
        'API_WORKERS=2'
    )
    if ($Domain) {
        $lines += "COMPOSE_FILE=docker-compose.yml$([IO.Path]::PathSeparator)docker-compose.tls.yml"
        $lines += "TARGETHUB_DOMAIN=$Domain"
    }
    if ($Image) { $lines += "TARGETHUB_IMAGE=$Image" }
    Write-EnvFile $lines
    Write-Host 'Wrote .env with generated secrets.'
}

if ($NoStart) { Write-Host 'Dependency and configuration setup complete (-NoStart).'; exit 0 }

$configuredImage = Get-EnvValue 'TARGETHUB_IMAGE'
if ($configuredImage -and $configuredImage -ne 'targethub:local') {
    & docker compose pull
    if ($LASTEXITCODE -ne 0) { Fail 'Image pull failed.' }
    $upArgs = @('--no-build')
} else {
    $upArgs = @('--build')
}

Write-Host 'Building and starting TargetHub...'
& docker compose up -d @upArgs --wait --wait-timeout 300
if ($LASTEXITCODE -ne 0) {
    & docker compose ps
    & docker compose logs --tail=80
    Fail 'TargetHub did not become healthy.'
}

try {
    Invoke-RestMethod -UseBasicParsing -TimeoutSec 10 "<scrubbed-url-domain>" | Out-Null
    Invoke-RestMethod -UseBasicParsing -TimeoutSec 10 "<scrubbed-url-domain>" | Out-Null
} catch {
    Fail "API verification failed: $($_.Exception.Message)"
}

$publicUrl = Get-EnvValue 'TARGETHUB_PUBLIC_URL'
Write-Host ''
Write-Host 'TargetHub installation completed successfully.' -ForegroundColor Green
Write-Host "UI: $publicUrl/app"
try {
    $status = Invoke-RestMethod -UseBasicParsing -TimeoutSec 5 "<scrubbed-url-domain>"
    if ($status.setup_required) {
        Write-Host 'First-admin bootstrap token:'
        Write-Host "  $(Get-EnvValue 'ADMIN_BOOTSTRAP_TOKEN')"
    }
} catch { Write-Warning 'Could not query setup status.' }
Write-Host "Secrets are stored in $EnvFile with restricted ACLs."
