"""install.ps1: syntax and argument validation (runs where PowerShell 7 is available)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

INSTALL_PS1 = Path(__file__).resolve().parents[1] / "app" / "web" / "agent" / "install.ps1"
UPGRADE_PS1 = Path(__file__).resolve().parents[1] / "app" / "web" / "agent" / "upgrade.ps1"
UPGRADE_CMD = Path(__file__).resolve().parents[1] / "app" / "web" / "agent" / "upgrade-agent.cmd"
PWSH = os.environ.get("TARGETHUB_PWSH") or shutil.which("pwsh")

def _pwsh(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([PWSH, "-NoProfile", "-NonInteractive", *args], capture_output=True, text=True, timeout=60)


@pytest.mark.skipif(PWSH is None, reason="PowerShell (pwsh) not installed")
def test_installer_parses_without_errors():
    script = (
        "$t=$null;$e=$null;"
        f"[System.Management.Automation.Language.Parser]::ParseFile('{INSTALL_PS1}',[ref]$t,[ref]$e)|Out-Null;"
        "$e.Count"
    )
    assert _pwsh("-Command", script).stdout.strip() == "0"


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["-TargetHubUrl", "https://hub", "-EnrollmentToken", "t", "-AgentSha256", "abc"], "64-character"),
        (["-TargetHubUrl", "http://hub", "-EnrollmentToken", "t", "-AgentSha256", "a" * 64], "plain http"),
        (["-TargetHubUrl", "ftp://hub", "-EnrollmentToken", "t", "-AgentSha256", "a" * 64], "must start with https"),
    ],
)
@pytest.mark.skipif(PWSH is None, reason="PowerShell (pwsh) not installed")
def test_installer_rejects_bad_arguments(args, message):
    result = _pwsh("-File", str(INSTALL_PS1), *args)
    assert result.returncode != 0
    assert message in (result.stdout + result.stderr)


@pytest.mark.skipif(PWSH is None, reason="PowerShell (pwsh) not installed")
def test_enrollment_returns_parseable_windows_command(tmp_path, monkeypatch):
    from tests.helpers import api_client, auth, bootstrap

    with api_client(tmp_path, monkeypatch) as (client, _db):
        admin = bootstrap(client)
        enrollment = client.post("/api/v1/agents/enrollments", json={"agent_name": "win-host"}, headers=auth(admin)).json()
    command = enrollment["install_command_windows"].replace("'", "''")
    script = f"$t=$null;$e=$null;[System.Management.Automation.Language.Parser]::ParseInput('{command}',[ref]$t,[ref]$e)|Out-Null;$e.Count"
    assert _pwsh("-Command", script).stdout.strip() == "0"
    assert "-AllowInsecureHttp" in enrollment["install_command_windows"]  # test hub URL is http://
    assert "$r.Proxy=$null" in enrollment["install_command_windows"]
    assert "$r.Timeout=15000" in enrollment["install_command_windows"]
    assert "$r.AddRange([long]$off,[long]($off+4095))" in enrollment["install_command_windows"]
    assert "$u='http://" in enrollment["install_command_windows"]
    assert "-TargetHubUrl $u" in enrollment["install_command_windows"]
    assert "Invoke-WebRequest" not in enrollment["install_command_windows"]


def test_installer_downloads_targethub_files_without_system_proxy():
    content = INSTALL_PS1.read_text(encoding="utf-8")
    assert "function Download-TargetHubFile" in content
    assert "$request.AddRange($offset, $offset + 4095)" in content
    assert "for ($attempt = 1; $attempt -le 3; $attempt++)" in content
    assert "$request.Proxy = $null" in content
    assert "$request.ReadWriteTimeout = 15000" in content
    assert "function Assert-NotReparsePath" in content
    assert "function Set-RestrictedAcl" in content
    assert "function Protect-AgentConfigDirectory" in content
    assert "function Write-AgentConfig" in content
    assert "[IO.File]::CreateNew" not in content
    assert "[IO.FileMode]::CreateNew" in content
    assert "Set-RestrictedAcl $temporary $false" in content
    assert "Set-RestrictedAcl $ConfigPath $false" in content
    assert "$stream.Write($bytes, 0, $bytes.Length)" in content
    assert "$stream.Flush($true)" in content
    assert "[IO.File]::WriteAllText" not in content
    assert "& takeown /F $ConfigPath /A" in content
    assert "Protect-AgentConfigDirectory $ConfigDir" in content
    assert "Write-AgentConfig $ConfigPath $config" in content
    first_safe_dir = content.index("Assert-NotReparsePath $ConfigDir | Out-Null")
    create_dirs = content.index("New-Item -ItemType Directory -Force -Path $InstallDir, $ConfigDir")
    assert first_safe_dir < create_dirs
    first_acl = content.index("Protect-AgentConfigDirectory $ConfigDir")
    first_write = content.index("Write-AgentConfig $ConfigPath $config")
    assert first_acl < first_write
    assert "if ($LASTEXITCODE -ne 0) {" in content[first_acl:first_write]

    assert "& $VenvPython $AgentPath --config $ConfigPath --enroll-only" in content
    assert "if ($task.State -ne 'Running')" in content
    assert (
        'Download-TargetHubFile -Uri "$TargetHubUrl/web/agent/targethub_agent.py" -Destination $TempPath'
        in content
    )


@pytest.mark.skipif(PWSH is None, reason="PowerShell (pwsh) not installed")
def test_upgrade_script_parses_without_errors():
    script = (
        "$t=$null;$e=$null;"
        f"[System.Management.Automation.Language.Parser]::ParseFile('{UPGRADE_PS1}',[ref]$t,[ref]$e)|Out-Null;"
        "$e.Count"
    )
    assert _pwsh("-Command", script).stdout.strip() == "0"


def test_upgrade_script_preserves_agent_identity_and_updates_terminal_runtime():
    content = UPGRADE_PS1.read_text(encoding="utf-8")
    assert "EnrollmentToken" not in content
    assert "enroll-only" not in content
    assert "$Task.Actions" in content
    assert "$TaskAgentPaths" in content
    assert "$TaskPythonPaths" in content
    assert "$TargetHubUrl/web/agent/targethub_agent.py" in content
    assert "ExpectedAgentSha256" in content
    assert "pyserial==3.5" in content
    assert "cryptography==44.0.1" in content
    assert "paramiko==3.5.1" in content
    assert "Copy-Item -LiteralPath $AgentPath" in content
    assert "Move-Item -LiteralPath $TempAgent -Destination $AgentPath -Force" in content
    assert "Start-ScheduledTask -TaskName $Task.TaskName" in content
    assert "-EncodedCommand" in content
    assert "'-NoExit'" in content
    assert "Start-Transcript -LiteralPath $UpgradeLogPath -Force" in content
    assert "import serial, cryptography, paramiko" in content


def test_upgrade_command_downloads_and_elevates_upgrade_script():
    content = UPGRADE_CMD.read_text(encoding="utf-8")
    assert "fltmc >nul 2>&1" in content
    assert "if errorlevel 1 (" in content
    assert "Start-Process -FilePath '%ComSpec%' -Verb RunAs -WindowStyle Normal" in content
    assert "call" in content
    assert "%~f0" in content
    assert "pause; exit 1" in content
    assert "/web/agent/upgrade.ps1" in content
    assert "--noproxy \"*\"" in content
    assert "powershell.exe -NoProfile -ExecutionPolicy Bypass -File" in content


def test_upgrade_script_hash_matches_served_agent_runtime():
    import hashlib
    import re

    script = UPGRADE_PS1.read_text(encoding="utf-8")
    match = re.search(r"ExpectedAgentSha256\s*=\s*'([0-9a-f]{64})'", script)
    assert match is not None, "upgrade.ps1 must pin a 64-character Agent SHA-256"
    expected = match.group(1)
    actual = hashlib.sha256((INSTALL_PS1.parent / "targethub_agent.py").read_bytes()).hexdigest()
    assert expected == actual


def test_upgrade_script_reports_build_identity_after_install():
    content = UPGRADE_PS1.read_text(encoding="utf-8")
    assert "--version" in content
    assert "Agent SHA-256:" in content
