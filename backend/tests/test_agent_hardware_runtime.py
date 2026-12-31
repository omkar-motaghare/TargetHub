import importlib.util
import os
import pty
import stat
import time
from pathlib import Path

import pytest

RUNTIME_PATH = (
    Path(__file__).resolve().parents[1] / "app" / "web" / "agent" / "targethub_agent.py"
)


@pytest.fixture(scope="module")
def runtime():
    spec = importlib.util.spec_from_file_location("targethub_agent_hw", RUNTIME_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_gpio_tree(base: Path, line: int) -> Path:
    line_dir = base / f"gpio{line}"
    line_dir.mkdir(parents=True)
    (line_dir / "value").write_text("0")
    (line_dir / "direction").write_text("in")
    (base / "export").write_text("")
    return line_dir


def power_metadata(base: Path, **extra) -> dict:
    return {"backend": "sysfs", "gpio_base": str(base), "line": 17, "pulse_seconds": 0.05, **extra}


def test_sysfs_power_on_off_status_active_high(runtime, tmp_path):
    line_dir = make_gpio_tree(tmp_path, 17)
    power = runtime.PowerRuntime()
    meta = power_metadata(tmp_path)

    assert power.execute("on", meta)["success"]
    assert (line_dir / "value").read_text() == "1"
    assert (line_dir / "direction").read_text() == "high"
    assert power.execute("status", meta)["data"]["state"] == "on"
    assert power.execute("off", meta)["success"]
    assert (line_dir / "value").read_text() == "0"
    assert power.execute("status", meta)["data"]["state"] == "off"


def test_sysfs_power_active_low_inverts_levels(runtime, tmp_path):
    line_dir = make_gpio_tree(tmp_path, 17)
    power = runtime.PowerRuntime()
    meta = power_metadata(tmp_path, active_low=True)

    power.execute("on", meta)
    assert (line_dir / "value").read_text() == "0"
    assert power.execute("status", meta)["data"]["state"] == "on"
    power.execute("off", meta)
    assert (line_dir / "value").read_text() == "1"


def test_power_cycle_ends_on_and_records_off_then_on(runtime, tmp_path):
    line_dir = make_gpio_tree(tmp_path, 17)
    writes: list[str] = []
    gpio = runtime.SysfsGpio(str(tmp_path))
    original = gpio.write

    def spy(line, level):
        writes.append(str(level))
        original(line, level)

    gpio.write = spy
    power = runtime.PowerRuntime()
    power._backend = lambda _metadata: gpio
    result = power.execute("cycle", power_metadata(tmp_path))
    assert result["success"] and result["data"]["state"] == "on"
    assert writes == ["0", "1"]
    assert (line_dir / "value").read_text() == "1"


def test_reset_line_pulse_ends_deasserted(runtime, tmp_path):
    line_dir = make_gpio_tree(tmp_path, 17)
    power = runtime.PowerRuntime()
    result = power.execute("reset", power_metadata(tmp_path, kind="reset_line", active_low=True))
    assert result["success"] and result["data"]["state"] == "off"
    assert (line_dir / "value").read_text() == "1"


def test_power_rejects_bad_config_and_operation(runtime, tmp_path):
    power = runtime.PowerRuntime()
    assert not power.execute("on", {"backend": "sysfs"})["success"]
    assert not power.execute("on", {"backend": "nope", "line": 1})["success"]
    make_gpio_tree(tmp_path, 17)
    assert not power.execute("explode", power_metadata(tmp_path))["success"]


def test_gpiod_backend_holds_line_with_gpioset_process(runtime, tmp_path, monkeypatch):
    log = tmp_path / "gpioset.log"
    script = tmp_path / "gpioset"
    script.write_text(f"#!/bin/sh\necho \"$@\" >> {log}\nexec sleep 30\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")

    power = runtime.PowerRuntime()
    meta = {"backend": "gpiod", "chip": "gpiochip4", "line": 23, "active_low": True}

    def wait_for_lines(count: int) -> None:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not (log.exists() and len(log.read_text().splitlines()) >= count):
            time.sleep(0.05)

    assert power.execute("on", meta)["success"]
    wait_for_lines(1)
    assert power.execute("off", meta)["success"]
    wait_for_lines(2)
    assert log.read_text().splitlines() == [
        "--mode=signal --chip gpiochip4 23=0",
        "--mode=signal --chip gpiochip4 23=1",
    ]
    assert power.execute("status", meta)["data"]["state"] == "off"
    for gpio in power._gpiod.values():
        gpio._release(23)


def test_gpiod_reports_missing_tools_and_startup_errors(runtime, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    power = runtime.PowerRuntime()
    missing = power.execute("on", {"backend": "gpiod", "chip": "gpiochip4", "line": 23})
    assert not missing["success"] and "gpioset is not installed" in missing["message"]

    gpioset = tmp_path / "gpioset"
    gpioset.write_text("#!/bin/sh\necho 'line busy' >&2\nexit 1\n")
    gpioset.chmod(0o755)
    failed = power.execute("on", {"backend": "gpiod", "chip": "gpiochip4", "line": 23})
    assert not failed["success"] and "line busy" in failed["message"]


def test_router_rejects_agent_power_resources(runtime):
    router = runtime.OperationRouter({"resources": []})
    payload = {
        "resource_type": "power",
        "resource_key": "power:relay1",
        "operation": "on",
        "resource_metadata": {},
    }
    result = router.execute(payload)
    assert not result["success"] and "Unsupported resource type 'power'" in result["message"]


def test_serial_runtime_real_pty_roundtrip(runtime):
    master, slave = pty.openpty()
    path = os.ttyname(slave)
    serial = runtime.SerialRuntime()
    base = {
        "session_id": "s1",
        "resource_id": "r1",
        "resource_key": path,
        "resource_metadata": {"path": path, "timeout": 1.0},
    }
    try:
        assert serial.execute({**base, "operation": "open"})["success"]
        written = serial.execute({**base, "operation": "write", "params": {"text": "ping\n"}})
        assert written["success"]
        assert b"ping" in os.read(master, 64)
        os.write(master, b"pong\r\n")
        read = serial.execute({**base, "operation": "read", "params": {"size": 64}})
        assert "pong" in read["data"]["data_text"]
        assert serial.execute({**base, "operation": "close"})["success"]
    finally:
        serial.close_all()
        os.close(master)
        os.close(slave)
