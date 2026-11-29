<#
.SYNOPSIS
  One-command TargetHub server installation for Windows 10/11.
.DESCRIPTION
  Elevates through UAC, installs and starts Docker Desktop when required, verifies Docker
  Compose, generates secure configuration, starts TargetHub, opens a private/domain firewall
  rule, registers automatic startup, and verifies API health.
  NOTE: URLs are composed with System.UriBuilder on purpose (no literal scheme separators).
#>
[CmdletBinding()]
param(
    [string]$Project = 'targethub',
    [int]$Port = 8000,
    [string]$Bind = '0.0.0.0',
    [string]$Url = '',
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

function New-Url([string]$Scheme, [string]$HostName, [int]$UrlPort, [string]$Path = '') {
    $builder = [System.UriBuilder]::new($Scheme, $HostName, $UrlPort, $Path)
    return $builder.Uri.AbsoluteUri.TrimEnd('/')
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
    $argumentText = '-NoProfile -ExecutionPolicy Bypass -File "{0}"' -f $PSCommandPath
    foreach ($entry in $PSBoundParameters.GetEnumerator()) {
        if ($entry.Key -eq 'NoAutoElevate') { continue }
        if ($entry.Value -is [Management.Automation.SwitchParameter]) {
            if ($entry.Value.IsPresent) { $argumentText += ' -{0}' -f $entry.Key }
        } else {
            $safeValue = $entry.Value.ToString().Replace('"', '`"')
            $argumentText += ' -{0} "{1}"' -f $entry.Key, $safeValue
        }
    }
    try {
        $process = Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList $argumentText -Wait -PassThru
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

function Test-DockerCli { return [bool](Get-Command docker -ErrorAction SilentlyContinue) }

function Test-DockerEngine {
    if (-not (Test-DockerCli)) { return $false }
    return (Invoke-NativeQuietly { docker info }) -eq 0
}

function Start-DockerDesktop {
    $path = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
    if (-not (Test-Path $path)) { return $false }
    if (-not (Get-Process -Name 'Docker Desktop' -ErrorAction SilentlyContinue)) {
        Write-Host 'Starting Docker Desktop...'
        Start-Process -FilePath $path | Out-Null
    }
    return $true
}

function Wait-DockerEngine([int]$Seconds = 300) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    Write-Host "Waiting for Docker (up to $Seconds seconds)..."
    do {
        Update-ProcessPath
        if (Test-DockerEngine) { return $true }
        Start-Sleep -Seconds 5
    } while ((Get-Date) -lt $deadline)
    return $false
}

function Install-DockerDesktop {
    if ($SkipDependencyInstall) { Fail 'Docker Desktop is missing and -SkipDependencyInstall was specified.' }

    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Write-Host 'Installing Docker Desktop...'
        & winget install --id Docker.DockerDesktop --exact --silent --accept-package-agreements --accept-source-agreements --disable-interactivity
        if ($LASTEXITCODE -ne 0) { Fail "winget failed with exit code $LASTEXITCODE." }
    } else {
        $architecture = if ([Runtime.InteropServices.RuntimeInformation]::OSArchitecture -eq 'Arm64') { 'arm64' } else { 'amd64' }
        $installer = Join-Path $env:TEMP 'DockerDesktopInstaller.exe'
        $downloadUrl = New-Url 'https' 'desktop.docker.com' 443 "/win/main/$architecture/Docker Desktop Installer.exe"
        try {
            Invoke-WebRequest -UseBasicParsing -Uri $downloadUrl -OutFile $installer
            $process = Start-Process -FilePath $installer -ArgumentList 'install','--quiet','--accept-license','--backend=wsl-2' -Wait -PassThru
            if ($process.ExitCode -ne 0) { Fail "Docker Desktop installer failed with exit code $($process.ExitCode)." }
        } finally {
            Remove-Item $installer -Force -ErrorAction SilentlyContinue
        }
    }

    Update-ProcessPath
    if (-not (Test-DockerCli)) { Fail 'Docker was installed, but Windows must be restarted. Restart Windows and run the same command again.' }
}

function Ensure-Docker {
    Update-ProcessPath
    if (-not (Test-DockerCli)) { Install-DockerDesktop } else { Write-Host 'Docker CLI found.' }
    if ((Invoke-NativeQuietly { docker compose version }) -ne 0) { Fail 'Docker Compose v2 is unavailable.' }
    Write-Host 'Docker Compose v2 verified.'
    if (-not (Test-DockerEngine)) {
        if (-not (Start-DockerDesktop)) { Fail 'Docker Desktop could not be located.' }
        if (-not (Wait-DockerEngine)) { Fail 'Docker did not become ready. Complete any WSL 2, license, or restart prompt and run this command again.' }
    }
    Write-Host 'Docker engine verified.'
}

function Convert-ShellScriptsToLf([string]$RepositoryRoot) {
    $utf8 = [Text.UTF8Encoding]::new($false)
    Get-ChildItem -Path $RepositoryRoot -Recurse -File -Filter '*.sh' |
        Where-Object { $_.FullName -notmatch '[\\/](\.git|node_modules|\.venv)[\\/]' } |
        ForEach-Object {
            $text = [IO.File]::ReadAllText($_.FullName)
            $normalized = $text.Replace("`r`n", "`n").Replace("`r", "`n")
            if ($normalized -cne $text) { [IO.File]::WriteAllText($_.FullName, $normalized, $utf8) }
        }
}

function Get-ServerIPv4 {
    $route = Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue |
        Sort-Object RouteMetric | Select-Object -First 1
    if ($route) {
        $address = Get-NetIPAddress -AddressFamily IPv4 -InterfaceIndex $route.InterfaceIndex -ErrorAction SilentlyContinue |
            Where-Object { $_.IPAddress -notlike '169.254.*' } | Select-Object -First 1
        if ($address) { return $address.IPAddress }
    }
    return '127.0.0.1'
}

function New-RandomHex([int]$Bytes) {
    $buffer = [byte[]]::new($Bytes)
    $generator = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $generator.GetBytes($buffer) } finally { $generator.Dispose() }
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

function Set-EnvValue([string]$Name, [string]$Value) {
    $kept = @(Get-Content $script:EnvFile | Where-Object { $_ -notmatch "^$([regex]::Escape($Name))=" })
    Write-EnvFile ($kept + "$Name=$Value")
}

function Register-TargetHubStartup([string]$RepositoryRoot) {
    $taskName = 'TargetHub Server Startup'
    $command = "Set-Location '$RepositoryRoot'; `$docker = Join-Path `$env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'; if (Test-Path `$docker) { Start-Process `$docker }; for (`$i = 0; `$i -lt 60; `$i++) { docker info *> `$null; if (`$LASTEXITCODE -eq 0) { break }; Start-Sleep -Seconds 5 }; docker compose up -d"
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($command))
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -ExecutionPolicy Bypass -EncodedCommand $encoded"
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero)
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -RunLevel Highest -Force | Out-Null
}

function Ensure-Firewall([int]$ListenPort) {
    $name = 'TargetHub Server'
    if (-not (Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -DisplayName $name -Direction Inbound -Action Allow -Protocol TCP -LocalPort $ListenPort -Profile Private,Domain | Out-Null
    }
}

Restart-Elevated
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$EnvFile = Join-Path $Root '.env'

if ($Project -notmatch '^[a-z0-9][a-z0-9_-]*$') { Fail 'Invalid -Project.' }
if ($Port -lt 1 -or $Port -gt 65535) { Fail 'Invalid -Port.' }

Ensure-Docker
Convert-ShellScriptsToLf $Root
if (-not $Url) { $Url = New-Url 'http' (Get-ServerIPv4) $Port }

if ((Test-Path $EnvFile) -and -not $Force) {
    Write-Host 'Reusing existing .env.'
    # Repair a public URL written by an earlier faulty installer revision.
    $existingUrl = Get-EnvValue 'TARGETHUB_PUBLIC_URL'
    $parsed = $null
    if (-not [Uri]::TryCreate($existingUrl, [UriKind]::Absolute, [ref]$parsed)) {
        Write-Host "Repairing TARGETHUB_PUBLIC_URL -> $Url"
        Set-EnvValue 'TARGETHUB_PUBLIC_URL' $Url
    }
} else {
    if (Test-Path $EnvFile) { Copy-Item $EnvFile "$EnvFile.bak" -Force }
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
    if ($Image) { $lines += "TARGETHUB_IMAGE=$Image" }
    Write-EnvFile $lines
    Write-Host 'Wrote .env with generated secrets.'
}

if ($NoStart) { Write-Host 'Setup complete (-NoStart).'; exit 0 }

$configuredImage = Get-EnvValue 'TARGETHUB_IMAGE'
if ($configuredImage -and $configuredImage -ne 'targethub:local') {
    docker compose pull
    if ($LASTEXITCODE -ne 0) { Fail 'Image pull failed.' }
    $upArguments = @('--no-build')
} else {
    $upArguments = @('--build')
}

Write-Host 'Building and starting TargetHub...'
docker compose up -d @upArguments --wait --wait-timeout 300
if ($LASTEXITCODE -ne 0) {
    docker compose ps
    docker compose logs --tail=100
    Fail 'TargetHub did not become healthy.'
}

$liveUrl = New-Url 'http' '127.0.0.1' $Port '/health/live'
$readyUrl = New-Url 'http' '127.0.0.1' $Port '/health/ready'
try {
    Invoke-RestMethod -UseBasicParsing -TimeoutSec 10 -Uri $liveUrl | Out-Null
    Invoke-RestMethod -UseBasicParsing -TimeoutSec 10 -Uri $readyUrl | Out-Null
} catch {
    Fail "API verification failed: $($_.Exception.Message)"
}

Ensure-Firewall $Port
Register-TargetHubStartup $Root

Write-Host ''
Write-Host 'TargetHub installation completed successfully.' -ForegroundColor Green
Write-Host "Open: $(Get-EnvValue 'TARGETHUB_PUBLIC_URL')/app"
Write-Host "First-admin bootstrap token: $(Get-EnvValue 'ADMIN_BOOTSTRAP_TOKEN')"
Write-Host 'Automatic startup task registered. Docker containers use restart: unless-stopped.'
