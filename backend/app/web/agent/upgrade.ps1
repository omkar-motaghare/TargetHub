<#
.SYNOPSIS
  Upgrades an existing TargetHub Windows Agent in place.

.DESCRIPTION
  Preserves the existing Agent identity, credential and configuration. Downloads the Agent
  from the configured TargetHub server, verifies its SHA-256 digest, updates terminal
  dependencies, replaces the runtime and restarts all matching scheduled tasks.
#>
[CmdletBinding()]
param(
  [string]$TargetHubUrl = 'http://10.91.123.145:5051',
  [string]$ExpectedAgentSha256 = '834f8a4e600fe3a918fb603ec5549e8f558dc9f431020f2e49cfe8713503324b'
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Fail([string]$Message) {
  Write-Host "ERROR: $Message" -ForegroundColor Red
  exit 1
}

$principal = [Security.Principal.WindowsPrincipal]::new(
  [Security.Principal.WindowsIdentity]::GetCurrent()
)
if (-not $principal.IsInRole(
  [Security.Principal.WindowsBuiltInRole]::Administrator
)) {
  $LogPath = Join-Path $env:TEMP 'targethub-agent-upgrade.log'
  Remove-Item -LiteralPath $LogPath -Force -ErrorAction SilentlyContinue
  $scriptLiteral = "'" + $PSCommandPath.Replace("'", "''") + "'"
  $urlLiteral = "'" + $TargetHubUrl.Replace("'", "''") + "'"
  $logLiteral = "'" + $LogPath.Replace("'", "''") + "'"
  $elevatedCommand = (
    "& $scriptLiteral -TargetHubUrl $urlLiteral " +
    "-ExpectedAgentSha256 '$ExpectedAgentSha256' *> $logLiteral"
  )
  $encodedCommand = [Convert]::ToBase64String(
    [Text.Encoding]::Unicode.GetBytes($elevatedCommand)
  )
  $process = Start-Process `
    -FilePath 'powershell.exe' `
    -Verb RunAs `
    -Wait `
    -PassThru `
    -ArgumentList @(
      '-NoProfile',
      '-ExecutionPolicy',
      'Bypass',
      '-EncodedCommand',
      $encodedCommand
    )
  if (Test-Path -LiteralPath $LogPath) {
    Get-Content -LiteralPath $LogPath | ForEach-Object { Write-Host $_ }
  } else {
    Write-Host "The elevated upgrader did not create $LogPath."
  }
  exit $process.ExitCode
}

if ($ExpectedAgentSha256 -notmatch '^[0-9a-fA-F]{64}$') {
  Fail '-ExpectedAgentSha256 must be a 64-character hexadecimal digest.'
}

$TargetHubUrl = $TargetHubUrl.TrimEnd('/')
$InstallDir = Join-Path $env:ProgramFiles 'TargetHub\Agent'
$Tasks = @(Get-ScheduledTask -TaskName 'TargetHub Agent *')
if ($Tasks.Count -eq 0) {
  Fail 'No TargetHub Agent scheduled task was found.'
}

$TaskAgentPaths = @()
$TaskPythonPaths = @()
foreach ($Task in $Tasks) {
  foreach ($Action in @($Task.Actions)) {
    foreach ($match in [regex]::Matches([string]$Action.Arguments, '"([^"]+)"')) {
      $candidate = $match.Groups[1].Value
      if ($candidate -like '*targethub_agent.py') {
        $TaskAgentPaths += $candidate
      } elseif ($candidate -like '*python.exe') {
        $TaskPythonPaths += $candidate
      }
    }
  }
}

$AgentCandidates = @(
  (Join-Path $InstallDir 'targethub_agent.py')
) + $TaskAgentPaths
$PythonCandidates = @(
  (Join-Path $InstallDir 'venv\Scripts\python.exe')
) + $TaskPythonPaths
$AgentPath = $AgentCandidates |
  Where-Object { Test-Path -LiteralPath $_ } |
  Select-Object -First 1
$VenvPython = $PythonCandidates |
  Where-Object { Test-Path -LiteralPath $_ } |
  Select-Object -First 1
$TempAgent = Join-Path $env:TEMP "targethub_agent-$([guid]::NewGuid().ToString('N')).py"

Write-Host "Found $($Tasks.Count) TargetHub Agent scheduled task(s)."
if ($TaskAgentPaths.Count -gt 0) {
  Write-Host "Agent paths from scheduled tasks: $($TaskAgentPaths | Select-Object -Unique)"
}
if ($TaskPythonPaths.Count -gt 0) {
  Write-Host "Python paths from scheduled tasks: $($TaskPythonPaths | Select-Object -Unique)"
}

if (-not $AgentPath) {
  Fail (
    "Existing Agent file was not found. Checked: " +
    (($AgentCandidates | Select-Object -Unique) -join ', ')
  )
}
if (-not $VenvPython) {
  Fail (
    "Existing Agent Python was not found. Checked: " +
    (($PythonCandidates | Select-Object -Unique) -join ', ')
  )
}

Write-Host "Downloading Agent from $TargetHubUrl..."
& "$env:SystemRoot\System32\curl.exe" `
  --noproxy '*' `
  -fSLo $TempAgent `
  "$TargetHubUrl/web/agent/targethub_agent.py"
if ($LASTEXITCODE -ne 0) {
  Fail "Agent download failed with curl exit code $LASTEXITCODE."
}

try {
  $ActualSha256 = (Get-FileHash -LiteralPath $TempAgent -Algorithm SHA256).Hash.ToLowerInvariant()
  $ExpectedSha256 = $ExpectedAgentSha256.ToLowerInvariant()
  if ($ActualSha256 -ne $ExpectedSha256) {
    Fail "Agent checksum mismatch. Expected $ExpectedSha256, received $ActualSha256."
  }

  & $VenvPython -m pip install `
    --disable-pip-version-check `
    --quiet `
    --upgrade `
    pyserial==3.5 `
    cryptography==44.0.1 `
    paramiko==3.5.1
  if ($LASTEXITCODE -ne 0) {
    Fail 'Agent dependency update failed.'
  }

  $BackupPath = "$AgentPath.bak-$(Get-Date -Format 'yyyyMMddHHmmss')"
  foreach ($Task in $Tasks) {
    Stop-ScheduledTask -TaskName $Task.TaskName
  }

  try {
    Copy-Item -LiteralPath $AgentPath -Destination $BackupPath -Force
    Move-Item -LiteralPath $TempAgent -Destination $AgentPath -Force
  } finally {
    foreach ($Task in $Tasks) {
      Start-ScheduledTask -TaskName $Task.TaskName
    }
  }

  $InstalledSha256 = (
    Get-FileHash -LiteralPath $AgentPath -Algorithm SHA256
  ).Hash.ToLowerInvariant()
  if ($InstalledSha256 -ne $ExpectedSha256) {
    Fail "Installed Agent checksum mismatch: $InstalledSha256."
  }

  Start-Sleep -Seconds 5
  & $VenvPython $AgentPath --version
  Write-Host "Agent SHA-256: $InstalledSha256"
  Write-Host "Previous runtime backup: $BackupPath"
  Get-ScheduledTask -TaskName 'TargetHub Agent *' |
    Select-Object TaskName, State
} finally {
  if (Test-Path -LiteralPath $TempAgent) {
    Remove-Item -LiteralPath $TempAgent -Force -ErrorAction SilentlyContinue
  }
}
