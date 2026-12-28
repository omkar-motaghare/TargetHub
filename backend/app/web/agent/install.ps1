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
  [switch]$SkipTerminalDependencies,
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

function Assert-NotReparsePath([string]$Path) {
  $fullPath = [IO.Path]::GetFullPath($Path)
  $current = [IO.Directory]::GetParent([IO.Path]::GetFullPath($fullPath))
  while ($null -ne $current) {
    if ($current.Exists -and (($current.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
      Fail "Refusing reparse-point config path component: $($current.FullName)"
    }
    $current = $current.Parent
  }
  if (Test-Path -LiteralPath $fullPath) {
    $item = Get-Item -LiteralPath $fullPath -Force
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
      Fail "Refusing reparse-point config path: $fullPath"
    }
  }
  return $fullPath
}

function Set-RestrictedAcl([string]$Path, [bool]$Directory) {
  $systemSid = [Security.Principal.SecurityIdentifier]::new('S-1-5-18')
  $adminsSid = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
  $acl = if ($Directory) {
    [Security.AccessControl.DirectorySecurity]::new()
  } else {
    [Security.AccessControl.FileSecurity]::new()
  }
  $acl.SetOwner($adminsSid)
  $acl.SetAccessRuleProtection($true, $false)
  $inheritance = if ($Directory) {
    [Security.AccessControl.InheritanceFlags]::ContainerInherit -bor `
      [Security.AccessControl.InheritanceFlags]::ObjectInherit
  } else {
    [Security.AccessControl.InheritanceFlags]::None
  }
  foreach ($identity in @($systemSid, $adminsSid)) {
    $rule = [Security.AccessControl.FileSystemAccessRule]::new(
      $identity,
      [Security.AccessControl.FileSystemRights]::FullControl,
      $inheritance,
      [Security.AccessControl.PropagationFlags]::None,
      [Security.AccessControl.AccessControlType]::Allow
    )
    $acl.AddAccessRule($rule) | Out-Null
  }
  Set-Acl -LiteralPath $Path -AclObject $acl

  $actual = Get-Acl -LiteralPath $Path
  $ownerSid = $actual.GetOwner([Security.Principal.SecurityIdentifier]).Value
  $identities = @($actual.Access | ForEach-Object {
    $_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value
  })
  if (
    $ownerSid -ne $adminsSid.Value -or
    $identities.Count -ne 2 -or
    $identities -notcontains $systemSid.Value -or
    $identities -notcontains $adminsSid.Value
  ) {
    Fail "TargetHub config ACL verification failed for $Path."
  }
}

function Protect-AgentConfigDirectory([string]$Path) {
  $safePath = Assert-NotReparsePath $Path
  $protectedRoot = if (
    $safePath.StartsWith(
      $env:ProgramData + [IO.Path]::DirectorySeparatorChar,
      [StringComparison]::OrdinalIgnoreCase
    )
  ) {
    [IO.Path]::GetFullPath($env:ProgramData)
  } elseif (
    $safePath.StartsWith(
      $env:ProgramFiles + [IO.Path]::DirectorySeparatorChar,
      [StringComparison]::OrdinalIgnoreCase
    )
  ) {
    [IO.Path]::GetFullPath($env:ProgramFiles)
  } else {
    [IO.Path]::GetPathRoot($safePath)
  }

  $directories = @()
  $current = [IO.DirectoryInfo]::new($safePath)
  while (
    $null -ne $current -and
    -not [string]::Equals(
      $current.FullName,
      $protectedRoot,
      [StringComparison]::OrdinalIgnoreCase
    )
  ) {
    if (-not $current.Exists) {
      Fail "TargetHub config directory is missing: $($current.FullName)"
    }
    $directories += $current
    $current = $current.Parent
  }
  foreach ($directory in ($directories | Select-Object -Last 1000 | Sort-Object {
    $_.FullName.Length
  })) {
    Assert-NotReparsePath $directory.FullName | Out-Null
    & takeown /F $directory.FullName /A | Out-Null
    if ($LASTEXITCODE -ne 0) {
      Fail "Unable to take ownership of the TargetHub config directory path."
    }
    Set-RestrictedAcl $directory.FullName $true
  }
}

function Write-AgentConfig([string]$Path, $Config) {
  $safePath = Assert-NotReparsePath $Path
  $directory = Split-Path -Parent $safePath
  Assert-NotReparsePath $directory | Out-Null
  $temporary = Join-Path $directory ".$([IO.Path]::GetRandomFileName())"
  $stream = $null
  try {
    $stream = [IO.File]::Open(
      $temporary,
      [IO.FileMode]::CreateNew,
      [IO.FileAccess]::Write,
      [IO.FileShare]::ReadWrite
    )
    Set-RestrictedAcl $temporary $false
    $json = $Config | ConvertTo-Json -Depth 5
    $utf8NoBom = New-Object Text.UTF8Encoding($false)
    $bytes = $utf8NoBom.GetBytes($json)
    $stream.Write($bytes, 0, $bytes.Length)
    $stream.Flush($true)
    $stream.Dispose()
    $stream = $null
    Assert-NotReparsePath $temporary | Out-Null
    Assert-NotReparsePath $safePath | Out-Null
    if (Test-Path -LiteralPath $safePath) {
      [IO.File]::Replace($temporary, $safePath, $null)
    } else {
      [IO.File]::Move($temporary, $safePath)
    }
  } finally {
    if ($null -ne $stream) { $stream.Dispose() }
    if (Test-Path -LiteralPath $temporary) {
      Remove-Item -LiteralPath $temporary -Force -ErrorAction SilentlyContinue
    }
  }
}

function Refresh-ProcessPath {
  $machinePath = [Environment]::GetEnvironmentVariable('Path', 'Machine')
  $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
  $env:Path = @($machinePath, $userPath) -join [IO.Path]::PathSeparator
}

function Download-TargetHubFile {
  param(
    [Parameter(Mandatory = $true)][string]$Uri,
    [Parameter(Mandatory = $true)][string]$Destination
  )

  $offset = [long]0
  $total = [long]-1
  $outputStream = [IO.File]::Create($Destination)
  try {
    while ($total -lt 0 -or $offset -lt $total) {
      $lastError = $null
      for ($attempt = 1; $attempt -le 3; $attempt++) {
        try {
          $request = [Net.HttpWebRequest]::Create($Uri)
          $request.Proxy = $null
          $request.Timeout = 15000
          $request.ReadWriteTimeout = 15000
          $request.AddRange($offset, $offset + 4095)
          $response = $request.GetResponse()
          try {
            $inputStream = $response.GetResponseStream()
            $memory = [IO.MemoryStream]::new()
            try {
              $inputStream.CopyTo($memory)
              $bytes = $memory.ToArray()
            } finally {
              $memory.Dispose()
              $inputStream.Dispose()
            }
            $contentRange = $response.Headers['Content-Range']
          } finally {
            $response.Dispose()
          }
          if (-not $bytes.Length) { throw 'TargetHub returned an empty download chunk' }
          $lastError = $null
          break
        } catch {
          $lastError = $_.Exception
          if ($attempt -lt 3) { Start-Sleep -Seconds ($attempt * 2) }
        }
      }
      if ($null -ne $lastError) { Fail "TargetHub download failed for '$Uri' at byte $offset`: $lastError" }
      $outputStream.Write($bytes, 0, $bytes.Length)
      $offset += $bytes.Length
      if ($contentRange) {
        $total = [long](($contentRange -split '/')[1])
      } else {
        $total = $offset
      }
    }
  } finally {
    $outputStream.Dispose()
  }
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
    $installerUrl = "https://www.python.org/ftp/python/3.12.8/$installerName"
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
Assert-NotReparsePath $ConfigDir | Out-Null
New-Item -ItemType Directory -Force -Path $InstallDir, $ConfigDir | Out-Null
Assert-NotReparsePath $ConfigDir | Out-Null
Protect-AgentConfigDirectory $ConfigDir
$AgentPath = Join-Path $InstallDir 'targethub_agent.py'
$TempPath = "$AgentPath.tmp"
Download-TargetHubFile -Uri "$TargetHubUrl/web/agent/targethub_agent.py" -Destination $TempPath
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
$VenvPath = Join-Path $InstallDir 'venv'
$VenvPython = Join-Path $VenvPath 'Scripts\python.exe'
if (-not (Test-Path -LiteralPath $VenvPython)) {
  & $PythonExe -m venv $VenvPath
  if ($LASTEXITCODE -ne 0) { Fail 'Unable to create the TargetHub Agent virtual environment.' }
}
if (-not $SkipPyserial) {
  & $VenvPython -m pip install --disable-pip-version-check --quiet --upgrade pyserial==3.5
  if ($LASTEXITCODE -ne 0) { Fail 'pyserial installation in the Agent virtual environment failed.' }
}
if (-not $SkipTerminalDependencies) {
  Write-Host 'Installing terminal dependencies for browser SSH and Telnet...'
  & $VenvPython -m pip install --disable-pip-version-check --quiet --upgrade cryptography==44.0.1 paramiko==3.5.1
  if ($LASTEXITCODE -ne 0) { Fail 'Terminal dependency installation failed.' }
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
  Write-AgentConfig $ConfigPath $config
}
Assert-NotReparsePath $ConfigPath | Out-Null
& takeown /F $ConfigPath /A | Out-Null
if ($LASTEXITCODE -ne 0) {
  Fail "Unable to take ownership of the TargetHub Agent config."
}
Set-RestrictedAcl $ConfigPath $false

# Enroll synchronously so installation succeeds only after TargetHub accepted this Agent.
Write-Host 'Enrolling Agent with TargetHub...'
& $VenvPython $AgentPath --config $ConfigPath --enroll-only
if ($LASTEXITCODE -ne 0) {
  Fail "Agent enrollment failed. Check the TargetHub URL, network route and one-time token."
}

# --- scheduled task ---------------------------------------------------------
$TaskName = "TargetHub Agent $Instance"
$cmdLine = "/c `"`"$VenvPython`" `"$AgentPath`" --config `"$ConfigPath`" >> `"$LogPath`" 2>&1`""
$action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument $cmdLine -WorkingDirectory $InstallDir
$trigger = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) `
  -StartWhenAvailable -MultipleInstances IgnoreNew
$taskPrincipal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
  -Principal $taskPrincipal -Description 'TargetHub Agent' -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName
Start-Sleep -Seconds 3
$task = Get-ScheduledTask -TaskName $TaskName
if ($task.State -ne 'Running') {
  $info = Get-ScheduledTaskInfo -TaskName $TaskName
  $logTail = if (Test-Path $LogPath) { (Get-Content $LogPath -Tail 20) -join [Environment]::NewLine } else { 'no Agent log yet' }
  Fail "Agent task did not remain running (state: $($task.State), result: $($info.LastTaskResult)). Log: $logTail"
}

Write-Host ''
Write-Host "TargetHub Agent installed and started: scheduled task '$TaskName'" -ForegroundColor Green
Write-Host "Python: $VenvPython"
Write-Host "Config: $ConfigPath"
Write-Host "Logs:   $LogPath"
Write-Host "Status: Get-ScheduledTask -TaskName '$TaskName' | Get-ScheduledTaskInfo"
Write-Host "Remove: Unregister-ScheduledTask -TaskName '$TaskName' -Confirm:`$false"
