from __future__ import annotations

import os
import re
from typing import Any

from app.providers import plugins
from app.providers.base import TargetProvider
from app.providers.dd_power import DDPowerProvider, build_dd_config
from app.providers.debugger import DebuggerProvider, build_debugger_provider_config
from app.providers.network import NetworkProvider, build_network_provider_config
from app.providers.serial import SerialProvider, SerialProviderConfig

# capability_type -> canonical provider family
CAPABILITY_PROVIDERS: dict[str, str] = {
    "serial": "serial",
    "power": "power",
    "reset": "power",
    "ssh": "terminal",
    "telnet": "terminal",
    "ftp": "ftp",
    "sftp": "sftp",
    "network": "network",
    "gdb": "tunnel",
    "jlink": "debugger",
    "tunnel": "tunnel",
}


# Families an Agent can execute natively (hardware attached to the Agent host).
AGENT_FAMILIES = {"serial", "tunnel", "terminal", "ftp", "sftp"}
POWER_DRIVERS = ("dd",)


def power_driver(provider_config: dict[str, Any] | None) -> str | None:
    cfg = provider_config or {}
    driver = str(cfg.get("driver", "")).strip().lower()
    if driver:
        if driver not in POWER_DRIVERS:
            raise ValueError(f"power driver must be one of: {', '.join(POWER_DRIVERS)}")
        return driver
    mode = str(cfg.get("mode", "")).strip().lower()
    if mode == "real":
        raise ValueError("generic HTTP power is no longer supported; configure driver 'dd'")
    if mode == "simulated":
        raise ValueError("simulated power providers are no longer supported")
    return None


def provider_mode(
    capability_type: str, provider_config: dict[str, Any] | None, agent_backed: bool
) -> str:
    """How a capability is executed: agent | dd | http | plugin | unconfigured."""
    family = CAPABILITY_PROVIDERS.get(capability_type)
    cfg = provider_config or {}
    mode = str(cfg.get("mode", "")).strip().lower()
    driver = str(cfg.get("driver", "")).strip().lower()
    if mode == "simulated" or driver == "simulated":
        raise ValueError("simulated providers are no longer supported")
    if agent_backed and family in AGENT_FAMILIES:
        return "agent"
    if family == "power":
        return power_driver(cfg) or "unconfigured"
    if plugins.find(capability_type, cfg.get("driver")) is not None:
        return "plugin"
    if family == "serial":
        return "serial" if cfg.get("port") else "unconfigured"
    return "http" if mode == "real" else ("unconfigured" if not mode else mode)


def env_prefix(provider_key: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9]+", "_", provider_key).strip("_").upper()
    return f"TARGETHUB_{normalized}"


def _build_serial(provider_key: str, provider_config: dict[str, Any]) -> TargetProvider:
    prefix = env_prefix(provider_key)
    port = os.getenv(f"{prefix}_PORT") or provider_config.get("port")
    if not port:
        raise ValueError(
            "Serial capability needs an Agent resource or a server-side port configuration"
        )

    baudrate = int(os.getenv(f"{prefix}_BAUDRATE", str(provider_config.get("baudrate", 115200))))
    timeout = float(os.getenv(f"{prefix}_TIMEOUT", str(provider_config.get("timeout", 0.2))))
    return SerialProvider(
        SerialProviderConfig(provider_key=provider_key, port=port, baudrate=baudrate, timeout=timeout)
    )


def _build_power(provider_key: str, provider_config: dict[str, Any]) -> TargetProvider:
    driver = power_driver(provider_config)
    if driver is None:
        raise ValueError("Power capability has no driver configured; choose DD")
    if driver == "dd":
        return DDPowerProvider(provider_key, build_dd_config(provider_config))
    raise ValueError("Power capability supports only the DD driver")


def _require_real(family: str, provider_config: dict[str, Any]) -> None:
    mode = str(provider_config.get("mode", "")).strip().lower()
    if mode == "simulated":
        raise ValueError(f"simulated {family} providers are no longer supported")
    if mode != "real":
        raise ValueError(f"{family} capability requires a real provider configuration")


def _build_network(
    capability_type: str,
    provider_key: str,
    provider_config: dict[str, Any],
) -> TargetProvider:
    _require_real(capability_type, provider_config)
    parsed = build_network_provider_config(provider_key, capability_type, provider_config)
    return NetworkProvider(parsed)


def _build_debugger(provider_key: str, provider_config: dict[str, Any]) -> TargetProvider:
    _require_real("debugger", provider_config)
    parsed = build_debugger_provider_config(provider_key, provider_config)
    return DebuggerProvider(parsed)


def is_supported(capability_type: str) -> bool:
    return capability_type in CAPABILITY_PROVIDERS


def validate_provider_config(
    capability_type: str,
    provider_key: str | None,
    provider_config: dict[str, Any] | None,
    agent_backed: bool = False,
) -> None:
    """Reject provider configurations that cannot execute a real capability."""
    family = CAPABILITY_PROVIDERS.get(capability_type)
    if family is None:
        raise ValueError(f"Unsupported capability type '{capability_type}'")
    cfg = provider_config or {}
    mode = str(cfg.get("mode", "")).strip().lower()
    driver = str(cfg.get("driver", "")).strip().lower()
    if mode == "simulated" or driver == "simulated":
        raise ValueError("simulated providers are no longer supported")
    if agent_backed and family in AGENT_FAMILIES:
        return  # executed by the Agent with its local configuration
    if family in {"ftp", "sftp"}:
        raise ValueError(f"{capability_type} is Agent-backed only")
    plugin = None if family == "power" else plugins.find(capability_type, cfg.get("driver"))
    if plugin is not None:
        plugin.plugin.validate(provider_key or capability_type, cfg)
        return
    mode = provider_mode(capability_type, cfg, agent_backed)
    if mode == "unconfigured":
        raise ValueError(f"{capability_type} capability has no real backend configured")
    if family == "power":
        driver = power_driver(cfg)
        if driver is None:
            raise ValueError(
                "Power capability needs provider_config.driver set to 'dd'"
            )
        if driver == "dd":
            build_dd_config(cfg)
    if family == "network" or family == "terminal":
        build_network_provider_config(provider_key or capability_type, capability_type, provider_config)
    if family == "debugger":
        build_debugger_provider_config(provider_key or capability_type, provider_config)


def build_provider(
    capability_type: str, provider_key: str, provider_config: dict[str, Any] | None = None
) -> TargetProvider:
    """Return a provider instance for the given capability type.

    Every returned provider executes against configured hardware or a real
    controller; there is no demonstration fallback.
    """
    provider_config = provider_config or {}
    family = CAPABILITY_PROVIDERS.get(capability_type)
    if family is None:
        raise ValueError(f"Unsupported capability type '{capability_type}'")

    removed_mode = str(provider_config.get("mode", "")).strip().lower()
    removed_driver = str(provider_config.get("driver", "")).strip().lower()
    if removed_mode == "simulated" or removed_driver == "simulated":
        raise ValueError("simulated providers are no longer supported")
    plugin = None if family == "power" else plugins.find(capability_type, provider_config.get("driver"))
    if plugin is not None:
        plugin.plugin.validate(provider_key, provider_config)
        return plugins.build(plugin, provider_key, provider_config)

    if family == "serial":
        return _build_serial(provider_key, provider_config)
    if family == "power":
        return _build_power(provider_key, provider_config)
    if family == "network" or family == "terminal":
        return _build_network(capability_type, provider_key, provider_config)
    if family == "debugger":
        return _build_debugger(provider_key, provider_config)
    raise ValueError(f"Unsupported capability type '{capability_type}'")
