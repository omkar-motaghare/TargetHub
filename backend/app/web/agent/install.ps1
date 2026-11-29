<#
.SYNOPSIS
  Installs the TargetHub Agent on Windows and registers it to start at boot.

.DESCRIPTION
  Installs Python 3.12 when Python 3.10+ is unavailable, downloads and verifies
  targethub_agent.py, installs pyserial, enrolls the agent, protects its configuration,
  and registers a Scheduled Task that runs as SYSTEM at startup and restarts on failure.
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)][string]$TargetHubUrl,
  [Parameter(Mandatory = $true)][string]$EnrollmentToken,
  [Parameter(Mandatory = $true)][string]$AgentSha256,
  [switch]$AllowInsecureHttp,
  [switch]$SkipPyserial,
  [switch]$SkipDependencyInstall,
  [string]$InstallDir = '',
  [string]$ConfigDir = '',
  [string]$Python = ''
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Fail([string]$Message) {
  Write-Host "ERROR: $Message" -ForegroundColor Red
  exit 1
}

function Refresh-ProcessPath {
  $machinePath = [Environment]::GetEnvironmentVariable('Path', 'Machine')
  $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
  $env:Path = @($machinePath, $userPath) -join [IO.Path]::PathSeparator
}

# --- validation -------------------------------------------------------------
if ($AgentSha256 -notmatch '^[0-9a-fA-F]{64}$') { Fail '-AgentSha256 must be a 64-character hex digest.' }
if ($TargetHubUrl -match '^http://') {
  if (-not $AllowInsecureHttp) { Fail 'Refusing plain HTTP TargetHub URL; use HTTPS or pass -AllowInsecureHttp.' }
} elseif ($TargetHubUrl -notmatch '^https://') {
  Fail '-TargetHubUrl must use HTTPS, or HTTP with -AllowInsecureHttp.'
}
$TargetHubUrl = $TargetHubUrl.TrimEnd('/')
if (-not $InstallDir) { $InstallDir = Join-Path $env:ProgramFiles 'TargetHub\Agent' }
if (-not $ConfigDir) { $ConfigDir = Join-Path $env:ProgramData 'TargetHub\agent' }

$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
  Fail 'Run the generated enrollment command from PowerShell opened with Run as administrator.'
}

# --- Python dependency bootstrap -------------------------------------------
function Find-Python {
  Refresh-ProcessPath
  if ($Python) {
    if (-not (Test-Path $Python)) { return $null }
    $explicitVersion = & $Python -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>$null
    if ($LASTEXITCODE -eq 0 -and [version]$explicitVersion -ge [version]'3.10') { return (Resolve-Path $Python).Path }
    return $null
  }

  foreach ($candidate in @('py', 'python', 'python3')) {
    $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
    if ($null -eq $cmd) { continue }
    $exe = $cmd.Source
    $arguments = @()
    if ($candidate -eq 'py') { $arguments = @('-3') }
    try {
      $version = & $exe @arguments -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>$null
      if ($LASTEXITCODE -eq 0 -and [version]$version -ge [version]'3.10') {
        return (& $exe @arguments -c 'import sys; print(sys.executable)').Trim()
      }
    } catch { continue }
  }

  $machineCandidates = @(
    (Join-Path $env:ProgramFiles 'Python312\python.exe'),
    (Join-Path $env:ProgramFiles 'Python311\python.exe'),
    (Join-Path $env:ProgramFiles 'Python310\python.exe')
  )
  foreach ($candidate in $machineCandidates) {
    if (Test-Path $candidate) { return $candidate }
  }
  return $null
}

function Install-Python {
  if ($SkipDependencyInstall) { Fail 'Python 3.10+ is missing and -SkipDependencyInstall was specified.' }

  $winget = Get-Command winget -ErrorAction SilentlyContinue
  if ($winget) {
    Write-Host 'Python 3.10+ is not installed. Installing Python 3.12 with Windows Package Manager...'
    & winget install --id Python.Python.3.12 --exact --silent --scope machine --accept-package-agreements --accept-source-agreements --disable-interactivity
    if ($LASTEXITCODE -ne 0) { Fail "Python installation through winget failed with exit code $LASTEXITCODE." }
  } else {
    $architecture = [Runtime.InteropServices.RuntimeInformation]::OSArchitecture
    if ($architecture -eq [Runtime.InteropServices.Architecture]::Arm64) {
      $installerName = 'python-3.12.8-arm64.exe'
    } else {
      $installerName = 'python-3.12.8-amd64.exe'
    }
    $installerUrl = "https://<scrubbed-url-domain>/ftp/python/3.12.8/$installerName"
    $installerPath = Join-Path $env:TEMP $installerName
    Write-Host 'Windows Package Manager is unavailable. Downloading the official Python 3.12 installer...'
    try {
      Invoke-WebRequest -UseBasicParsing -Uri $installerUrl -OutFile $installerPath
      $process = Start-Process -FilePath $installerPath -ArgumentList '/quiet','InstallAllUsers=1','PrependPath=1','Include_pip=1','Include_launcher=1','Include_test=0' -Wait -PassThru
      if ($process.ExitCode -ne 0) { Fail "Python installer failed with exit code $($process.ExitCode)." }
    } finally {
      Remove-Item $installerPath -Force -ErrorAction SilentlyContinue
    }
  }
  Refresh-ProcessPath
}

$PythonExe = Find-Python
if (-not $PythonExe) {
  Install-Python
  $PythonExe = Find-Python
}
if (-not $PythonExe) { Fail 'Python installation completed, but Python 3.10+ could not be located. Restart Windows and run a newly generated enrollment command.' }
Write-Host "Using Python: $PythonExe"

# --- download + verify ------------------------------------------------------
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 -bor [Net.ServicePointManager]::SecurityProtocol
New-Item -ItemType Directory -Force -Path $InstallDir, $ConfigDir | Out-Null
$AgentPath = Join-Path $InstallDir 'targethub_agent.py'
$TempPath = "$AgentPath.tmp"
Invoke-WebRequest -UseBasicParsing -Uri "$TargetHubUrl/web/agent/targethub_agent.py" -OutFile $TempPath
$actual = (Get-FileHash -Path $TempPath -Algorithm SHA256).Hash
if ($actual -ne $AgentSha256) {
  Remove-Item -Force $TempPath
  Fail "Agent checksum mismatch (expected $AgentSha256, got $actual); aborting."
}
& $PythonExe -c "import ast,sys; ast.parse(open(sys.argv[1], encoding='utf-8').read())" $TempPath
if ($LASTEXITCODE -ne 0) { Remove-Item -Force $TempPath; Fail 'Downloaded agent is not valid Python.' }
Move-Item -Force $TempPath $AgentPath

if (-not $SkipPyserial) {
  Write-Host 'Installing pyserial for serial and COM-port support...'
  & $PythonExe -m ensurepip --upgrade 2>$null
  & $PythonExe -m pip install --disable-pip-version-check --quiet --upgrade pyserial
  if ($LASTEXITCODE -ne 0) { Fail 'pyserial installation failed; the Windows agent cannot provide COM-port resources.' }
}

# --- configuration ----------------------------------------------------------
$sha = [Security.Cryptography.SHA256]::Create()
$tokenHash = -join ($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($EnrollmentToken)) | ForEach-Object { $_.ToString('x2') })
$Instance = $tokenHash.Substring(0, 16)
$ConfigPath = Join-Path $ConfigDir "$Instance.json"
$LogPath = Join-Path $ConfigDir "$Instance.log"

if (-not (Test-Path $ConfigPath) -or -not (Select-String -Path $ConfigPath -Pattern '"agent_id"' -Quiet)) {
  $config = [ordered]@{
    targethub_url               = $TargetHubUrl
    enrollment_token            = $EnrollmentToken
    heartbeat_interval          = 15
    operation_poll_wait_seconds = 10
    request_timeout             = 15
    allow_insecure_http         = [bool]$AllowInsecureHttp
    resources                   = @()
  }
  $config | ConvertTo-Json -Depth 5 | Set-Content -Path $ConfigPath -Encoding UTF8
}
& icacls $ConfigDir /inheritance:r /grant:r 'SYSTEM:(OI)(CI)F' 'Administrators:(OI)(CI)F' | Out-Null

# --- scheduled task ---------------------------------------------------------
$TaskName = "TargetHub Agent $Instance"
$cmdLine = "/c `"`"$PythonExe`" `"$AgentPath`" --config `"$ConfigPath`" >> `"$LogPath`" 2>&1`""
$action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument $cmdLine -WorkingDirectory $InstallDir
$trigger = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) `
  -StartWhenAvailable -MultipleInstances IgnoreNew
$taskPrincipal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
  -Principal $taskPrincipal -Description 'TargetHub Agent' -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName

Write-Host ''
Write-Host "TargetHub Agent installed and started: scheduled task '$TaskName'" -ForegroundColor Green
Write-Host "Python: $PythonExe"
Write-Host "Config: $ConfigPath"
Write-Host "Logs:   $LogPath"
Write-Host "Status: Get-ScheduledTask -TaskName '$TaskName' | Get-ScheduledTaskInfo"
Write-Host "Remove: Unregister-ScheduledTask -TaskName '$TaskName' -Confirm:`$false"
