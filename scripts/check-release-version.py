#!/usr/bin/env python3
"""Verify that release version sources agree with a requested version."""

from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def fail(message: str) -> None:
    raise SystemExit(message)


def expect(name: str, actual: str, expected: str) -> None:
    if actual != expected:
        fail(f"{name}: expected {expected}, found {actual}")


def toml_version(path: str) -> str:
    with (ROOT / path).open("rb") as file:
        return tomllib.load(file)["project"]["version"]


def json_version(path: str) -> str:
    return json.loads((ROOT / path).read_text())["version"]


def main() -> None:
    if len(sys.argv) != 2 or not re.fullmatch(r"\d+\.\d+\.\d+", sys.argv[1].removeprefix("v")):
        fail("usage: check-release-version.py vX.Y.Z (or X.Y.Z)")
    expected = sys.argv[1].removeprefix("v")

    expect("backend/pyproject.toml", toml_version("backend/pyproject.toml"), expected)
    expect("sdk/python/pyproject.toml", toml_version("sdk/python/pyproject.toml"), expected)
    for path in (
        "frontend/package.json",
        "frontend/package-lock.json",
        "vscode-extension/package.json",
        "vscode-extension/package-lock.json",
    ):
        expect(path, json_version(path), expected)

    uv_lock = (ROOT / "backend/uv.lock").read_text()
    backend_match = re.search(
        r'\[\[package\]\]\nname = "targethub-backend"\nversion = "([^"]+)"', uv_lock
    )
    expect("backend/uv.lock", backend_match.group(1) if backend_match else "", expected)

    required_literals = {
        "backend/app/core/config.py": f'app_version: str = "{expected}"',
        "backend/app/web/agent/targethub_agent.py": f'AGENT_VERSION = "{expected}"',
        "backend/Dockerfile": f"ARG APP_VERSION={expected}",
        ".env.example": f"TARGETHUB_VERSION={expected}",
        "docker-compose.yml": f"TARGETHUB_VERSION:-{expected}",
    }
    for path, literal in required_literals.items():
        if literal not in (ROOT / path).read_text():
            fail(f"{path}: missing version literal {literal}")
    if f"## v{expected} " not in (ROOT / "CHANGELOG.md").read_text():
        fail(f"CHANGELOG.md: missing released v{expected} section")

    print(f"release version sources match {expected}")


if __name__ == "__main__":
    main()
