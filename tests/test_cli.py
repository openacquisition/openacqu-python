"""CLI tests using FakeI2CBus (no hardware)."""

from __future__ import annotations

import pytest

from openacqu.calibration import (
    RECORD_SIZE,
    format_unix,
    pack,
    read_record,
    update_boil,
    update_ice,
    write_record,
)
from openacqu.chips.eeprom_24aa025e48 import EUI48_OFFSET, USER_MEMORY_SIZE, EEPROM24AA025E48
from openacqu.chips.lp5817 import LP5817
from openacqu.colors import INDICATOR_COLORS, indicator_pwm
from openacqu.chips.fxl6408 import DEFAULT_ADDRESS as FXL_ADDR
from openacqu.chips.mcp9600 import DEFAULT_ADDRESS as MCP_ADDR, EXPECTED_DEVICE_ID, MCP9600
from openacqu.chips.sc18is606 import DEFAULT_ADDRESS as BRIDGE_ADDR
from openacqu.cli import main
from openacqu.product import ProductNumber
from openacqu.transport.fake import FakeI2CBus
from openacqu.transport.fake_sc18is606 import FakeSC18IS606


def _bus_with_temp_probe() -> FakeI2CBus:
    bus = FakeI2CBus()
    bus.memory(FXL_ADDR)[0x0F] = ProductNumber.TEMPERATURE
    bus.memory(0x50)[EUI48_OFFSET : EUI48_OFFSET + 6] = bytes(
        [0x00, 0x04, 0xA3, 0x11, 0x22, 0x33]
    )
    mcp = bus.memory(MCP_ADDR)
    mcp[0x00:0x02] = bytes([0x01, 0x00])  # 16.0 °C hot
    mcp[0x02:0x04] = bytes([0x00, 0x40])  # 4.0 °C cold
    mcp[0x04] = 0x40  # TH_UPDATE
    mcp[0x05] = 0x00  # type K, filter 0
    mcp[0x06] = 0x00  # 18-bit ADC
    mcp[0x20:0x22] = bytes([EXPECTED_DEVICE_ID, 0x10])
    return bus


def test_cli_product_and_eui48(capsys) -> None:
    bus = _bus_with_temp_probe()
    assert main(["product"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "0x01"

    assert main(["eui48"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "00-04-A3-11-22-33"


def test_cli_temp_read_status_type_filter_resolution(capsys) -> None:
    bus = _bus_with_temp_probe()

    assert main(["temp", "read", "--no-wait"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "16.0000"

    assert main(["temp", "cold"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "4.0000"

    assert main(["temp", "status"], bus=bus) == 0
    assert "ready=True" in capsys.readouterr().out

    assert main(["temp", "type"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "K"
    assert main(["temp", "type", "T"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "T"

    assert main(["temp", "filter", "3"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "3"

    assert main(["temp", "resolution", "16"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "16"
    assert main(["temp", "resolution"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "16"


def test_cli_temp_stream_period(capsys, monkeypatch) -> None:
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr("openacqu.cli.time.sleep", sleep)
    bus = _bus_with_temp_probe()
    assert main(["temp", "stream"], bus=bus) == 0
    assert sleeps == [0.5, 0.5, 0.5]
    assert capsys.readouterr().out == "16.0000\n" * 3

    sleeps.clear()
    assert main(["temp", "stream", "--period", "0.25"], bus=bus) == 0
    assert sleeps == [0.25, 0.25, 0.25]
    capsys.readouterr()
    assert main(["temp", "stream", "--period", "0"], bus=bus) == 1
    assert "period must be > 0" in capsys.readouterr().err


def test_cli_temp_read_applies_calibration(capsys, monkeypatch) -> None:
    monkeypatch.setattr(EEPROM24AA025E48, "write_cycle_s", 0)
    bus = _bus_with_temp_probe()
    write_record(
        EEPROM24AA025E48(bus),
        update_boil(
            update_ice(None, reading_c=1.875, true_c=0.0, at=1, force=False),
            reading_c=100.0,
            pressure_kpa=101.325,
            true_c=100.0,
            at=2,
            force=False,
        ),
    )
    bus.memory(MCP_ADDR)[0x00:0x02] = bytes([0x00, 0x1E])  # 1.875 °C

    assert main(["temp", "read", "--no-wait"], bus=bus) == 0
    assert float(capsys.readouterr().out.strip()) == pytest.approx(0.0, abs=0.001)
    assert main(["temp", "read", "--no-wait", "--raw"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "1.8750"
    assert main(["temp", "cold"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "4.0000"

    raw = bytearray(pack(read_record(EEPROM24AA025E48(bus))))
    raw[8] ^= 0xFF
    bus.memory(0x50)[:RECORD_SIZE] = raw
    assert main(["temp", "read", "--no-wait"], bus=bus) == 1
    assert "cal clear" in capsys.readouterr().err
    assert main(["temp", "read", "--no-wait", "--raw"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "1.8750"


def test_cli_led_and_identify(capsys) -> None:
    bus = _bus_with_temp_probe()
    assert main(["led", "set", "1", "2", "3"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "1 2 3"
    assert main(["led", "get"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "1 2 3"
    assert main(["led", "color", "red", "--brightness", "1"], bus=bus) == 0
    out = capsys.readouterr().out.strip()
    assert out.startswith("red -> ")
    assert main(["led", "off"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "off"

    assert main(["temp", "identify"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "0x40 0x10 (1.0)"


def test_cli_led_cycle_dwells_and_ends_off(capsys, monkeypatch) -> None:
    sleeps: list[float] = []
    calls: list[tuple] = []
    monkeypatch.setattr("openacqu.cli.time.sleep", lambda seconds: sleeps.append(seconds))
    original_set = LP5817.set_pwm
    original_off = LP5817.off

    def set_pwm(self, red, green, blue):
        calls.append(("pwm", (red, green, blue)))
        return original_set(self, red, green, blue)

    def off(self):
        calls.append(("off",))
        return original_off(self)

    monkeypatch.setattr(LP5817, "set_pwm", set_pwm)
    monkeypatch.setattr(LP5817, "off", off)
    bus = _bus_with_temp_probe()
    assert main(["led", "cycle", "--dwell", "0.25"], bus=bus) == 0
    assert calls[0] == ("off",)
    assert calls[-2] == ("off",)
    assert [item[1] for item in calls if item[0] == "pwm" and item[1] != (0, 0, 0)] == [
        indicator_pwm(name) for name, _color in INDICATOR_COLORS
    ]
    assert sleeps == [0.25] * (len(INDICATOR_COLORS) + 2)
    assert bus.memory(0x2D)[0x18:0x1B] == bytes([0, 0, 0])
    out = capsys.readouterr().out
    assert out.startswith("off\n")
    assert "green #00ff00 ->" in out
    assert out.endswith("off\n")


def test_cli_led_cycle_start_and_bad_dwell(capsys, monkeypatch) -> None:
    calls: list[tuple[int, int, int]] = []
    monkeypatch.setattr("openacqu.cli.time.sleep", lambda _seconds: None)
    original_set = LP5817.set_pwm

    def set_pwm(self, red, green, blue):
        calls.append((red, green, blue))
        return original_set(self, red, green, blue)

    monkeypatch.setattr(LP5817, "set_pwm", set_pwm)
    bus = _bus_with_temp_probe()
    assert main(["led", "cycle", "--start", "blue", "--dwell", "0.1"], bus=bus) == 0
    names = [name for name, _color in INDICATOR_COLORS]
    index = names.index("blue")
    rotated = names[index:] + names[:index]
    shown = [pwm for pwm in calls if pwm != (0, 0, 0)]
    assert shown[0] == indicator_pwm("blue")
    assert shown == [indicator_pwm(name) for name in rotated]
    capsys.readouterr()
    assert main(["led", "cycle", "--start", "pink"], bus=bus) == 1
    assert "unknown indicator color" in capsys.readouterr().err
    assert main(["led", "cycle", "--dwell", "0"], bus=bus) == 1


def test_cli_eeprom_stress_refuses_without_yes(capsys, monkeypatch) -> None:
    monkeypatch.setattr(EEPROM24AA025E48, "write_cycle_s", 0)
    bus = _bus_with_temp_probe()
    bus.memory(0x50)[0x10] = 0x5A
    assert main(["eeprom", "stress"], bus=bus) == 1
    assert bus.memory(0x50)[0x10] == 0x5A
    captured = capsys.readouterr()
    assert "will be erased" in captured.out
    assert "without --yes" in captured.err


def test_cli_eeprom_stress_yes(capsys, monkeypatch) -> None:
    monkeypatch.setattr(EEPROM24AA025E48, "write_cycle_s", 0)
    bus = _bus_with_temp_probe()
    eui = bytes(bus.memory(0x50)[EUI48_OFFSET : EUI48_OFFSET + 6])
    assert main(["eeprom", "stress", "--yes", "--seed", "1"], bus=bus) == 0
    assert bus.memory(0x50)[:USER_MEMORY_SIZE] == bytes([0xFF]) * USER_MEMORY_SIZE
    assert bytes(bus.memory(0x50)[EUI48_OFFSET : EUI48_OFFSET + 6]) == eui
    out = capsys.readouterr().out
    assert "will be erased" in out
    assert "seed:  1" in out
    assert "passed:" in out
    assert "eui48 unchanged: 00-04-A3-11-22-33" in out


def test_cli_eeprom_read_write(capsys) -> None:
    bus = _bus_with_temp_probe()
    assert main(["eeprom", "write", "0x10", "aabb"], bus=bus) == 0
    capsys.readouterr()
    assert main(["eeprom", "read", "0x10", "2"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "aa bb"


def test_cli_info(capsys) -> None:
    bus = _bus_with_temp_probe()
    assert main(["info"], bus=bus) == 0
    out = capsys.readouterr().out
    assert "product:     0x01 (TEMPERATURE)" in out
    assert "eui48:       00-04-A3-11-22-33" in out
    assert "mcp9600 id:  0x40" in out


def test_cli_check_product_mismatch() -> None:
    bus = _bus_with_temp_probe()
    bus.memory(FXL_ADDR)[0x0F] = 0x99
    assert main(["--check-product", "product"], bus=bus) == 1


def _bus_with_ph_probe() -> FakeI2CBus:
    bus = FakeI2CBus()
    bus.memory(FXL_ADDR)[0x0F] = ProductNumber.PH
    bus.memory(0x50)[EUI48_OFFSET : EUI48_OFFSET + 6] = bytes(
        [0x00, 0x04, 0xA3, 0xAA, 0xBB, 0xCC]
    )
    bus.install(BRIDGE_ADDR, FakeSC18IS606())
    return bus


def test_cli_ph_configure_and_fields(capsys) -> None:
    bus = _bus_with_ph_probe()

    assert main(["ph", "configure"], bus=bus) == 0
    out = capsys.readouterr().out
    assert "config:  0x0000" in out
    assert "pga:     5 V/V" in out

    # Each CLI invocation opens a fresh probe; setters report the value written.
    assert main(["ph", "pga", "10"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "10"
    assert main(["ph", "vcm", "3/4"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "3/4"
    assert main(["ph", "vocm", "gnd"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "gnd"
    assert main(["ph", "diag", "on"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "on"
    assert main(["ph", "write", "0x0A00"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "0x0A00"

    assert main(["ph", "bridge"], bus=bus) == 0
    assert "0x28" in capsys.readouterr().out

    assert main(["ph", "info"], bus=bus) == 0
    info = capsys.readouterr().out
    assert "bridge:        0x28" in info
    assert "adc:           not configured" in info


def _cal_clock(monkeypatch) -> dict[str, int]:
    monkeypatch.setattr(EEPROM24AA025E48, "write_cycle_s", 0)
    clock = {"t": 1_700_000_000}
    monkeypatch.setattr("openacqu.cli.time.time", lambda: clock["t"])
    return clock


def test_cli_cal_points_are_stored_separately(capsys, monkeypatch) -> None:
    clock = _cal_clock(monkeypatch)
    bus = _bus_with_temp_probe()
    bus.memory(0x50)[RECORD_SIZE] = 0x5A

    assert main(["cal", "show"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "status: uncalibrated"

    assert main(["cal", "ice", "--reading", "1.875"], bus=bus) == 0
    ice_out = capsys.readouterr().out
    assert "ice: 1.8750 C" in ice_out
    assert "true: 0.0000 C" in ice_out
    assert "coefficients: incomplete (boiling point missing)" in ice_out
    assert bus.memory(0x50)[RECORD_SIZE] == 0x5A

    clock["t"] = 1_700_000_100
    assert main(
        ["cal", "boil", "--pressure", "101.325", "--reading", "100"],
        bus=bus,
    ) == 0
    assert "offset:" in capsys.readouterr().out

    assert main(["cal", "show"], bus=bus) == 0
    shown = capsys.readouterr().out
    assert "status: calibrated" in shown
    assert f"ice: 1.8750 C true 0.0000 C at {format_unix(1_700_000_000)}" in shown
    assert (
        "boil: 100.0000 C true 100.0000 C pressure 101.325 kPa "
        f"at {format_unix(1_700_000_100)}"
    ) in shown
    record = read_record(EEPROM24AA025E48(bus))
    assert record is not None
    assert record.ice_at == 1_700_000_000
    assert record.boil_at == 1_700_000_100
    assert record.coefficients_valid
    assert bus.memory(0x50)[RECORD_SIZE] == 0x5A


def test_cli_cal_boil_then_ice_preserves_pressure(capsys, monkeypatch) -> None:
    _cal_clock(monkeypatch)
    bus = _bus_with_temp_probe()
    assert main(
        ["cal", "boil", "--pressure", "101.3", "--reading", "99.993", "--true", "100"],
        bus=bus,
    ) == 0
    assert "incomplete (ice point missing)" in capsys.readouterr().out
    assert main(["cal", "ice", "--reading", "1.875"], bus=bus) == 0
    record = read_record(EEPROM24AA025E48(bus))
    assert record is not None
    assert record.pressure_pa == 101_300
    assert record.boil_true_mdeg == 100_000
    assert record.ice_reading_mdeg == 1875
    assert record.coefficients_valid


def test_cli_cal_rejects_bad_reading_and_pressure(capsys, monkeypatch) -> None:
    _cal_clock(monkeypatch)
    bus = _bus_with_temp_probe()
    assert main(["cal", "ice", "--reading", "1.875"], bus=bus) == 0
    capsys.readouterr()
    before = bytes(bus.memory(0x50)[:RECORD_SIZE])

    assert main(["cal", "ice", "--reading", "22"], bus=bus) == 1
    assert "pass --force" in capsys.readouterr().err
    assert bytes(bus.memory(0x50)[:RECORD_SIZE]) == before

    assert main(["cal", "ice", "--reading", "22", "--force"], bus=bus) == 1
    captured = capsys.readouterr()
    assert "replacing ice reading" in captured.out
    assert "without --yes" in captured.err
    assert bytes(bus.memory(0x50)[:RECORD_SIZE]) == before

    assert main(["cal", "ice", "--reading", "22", "--force", "--yes"], bus=bus) == 0
    capsys.readouterr()
    assert read_record(EEPROM24AA025E48(bus)).ice_reading_mdeg == 22_000

    assert main(["cal", "boil", "--pressure", "1013", "--reading", "100"], bus=bus) == 1
    assert "30 to 110" in capsys.readouterr().err
    assert main(
        ["cal", "boil", "--pressure", "0", "--reading", "100", "--force"],
        bus=bus,
    ) == 1
    assert "pressure must be > 0" in capsys.readouterr().err


def test_cli_cal_short_span_and_open_circuit(capsys, monkeypatch) -> None:
    _cal_clock(monkeypatch)
    bus = _bus_with_temp_probe()
    assert main(["cal", "ice", "--reading", "20", "--force"], bus=bus) == 0
    capsys.readouterr()
    before = bytes(bus.memory(0x50)[:RECORD_SIZE])
    assert main(
        ["cal", "boil", "--pressure", "101.325", "--reading", "20", "--force"],
        bus=bus,
    ) == 1
    assert "equal" in capsys.readouterr().err
    assert main(
        ["cal", "boil", "--pressure", "101.325", "--reading", "28", "--force"],
        bus=bus,
    ) == 1
    assert "10 C minimum" in capsys.readouterr().err
    assert bytes(bus.memory(0x50)[:RECORD_SIZE]) == before

    bus.memory(MCP_ADDR)[0x04] = 0x10
    assert main(["cal", "ice"], bus=bus) == 1
    assert "open" in capsys.readouterr().err
    assert bytes(bus.memory(0x50)[:RECORD_SIZE]) == before


def test_cli_cal_reads_thermocouple(capsys, monkeypatch) -> None:
    _cal_clock(monkeypatch)
    monkeypatch.setattr(MCP9600, "wait_for_temperature", lambda self, **kwargs: None)
    bus = _bus_with_temp_probe()
    bus.memory(MCP_ADDR)[0x00:0x02] = bytes([0x00, 0x1E])  # 1.875 C
    bus.memory(MCP_ADDR)[0x04] = 0x40
    assert main(["cal", "ice"], bus=bus) == 0
    assert "ice: 1.8750 C" in capsys.readouterr().out


def test_cli_cal_clear_and_corrupt(capsys, monkeypatch) -> None:
    _cal_clock(monkeypatch)
    bus = _bus_with_temp_probe()
    bus.memory(0x50)[RECORD_SIZE] = 0x5A
    assert main(["cal", "ice", "--reading", "1.875"], bus=bus) == 0
    capsys.readouterr()

    raw = bytearray(bus.memory(0x50)[:RECORD_SIZE])
    raw[8] ^= 0xFF
    bus.memory(0x50)[:RECORD_SIZE] = raw
    assert main(["cal", "show"], bus=bus) == 1
    assert "cal clear" in capsys.readouterr().err
    assert main(["cal", "ice", "--reading", "1.875"], bus=bus) == 1
    assert bytes(bus.memory(0x50)[:RECORD_SIZE]) == bytes(raw)

    assert main(["cal", "clear"], bus=bus) == 1
    assert "without --yes" in capsys.readouterr().err
    assert bytes(bus.memory(0x50)[:RECORD_SIZE]) == bytes(raw)

    assert main(["cal", "clear", "--yes"], bus=bus) == 0
    assert "erased" in capsys.readouterr().out
    assert bytes(bus.memory(0x50)[:RECORD_SIZE]) == bytes([0xFF]) * RECORD_SIZE
    assert bus.memory(0x50)[RECORD_SIZE] == 0x5A
    assert main(["cal", "show"], bus=bus) == 0
    assert capsys.readouterr().out.strip() == "status: uncalibrated"


def test_cli_cal_replace_prompt_abort(capsys, monkeypatch) -> None:
    _cal_clock(monkeypatch)

    class _Stdin:
        def isatty(self) -> bool:
            return True

        def readline(self, *args: object) -> str:
            return "no\n"

    monkeypatch.setattr("openacqu.cli.sys.stdin", _Stdin())
    bus = _bus_with_temp_probe()
    assert main(["cal", "ice", "--reading", "1.875"], bus=bus) == 0
    capsys.readouterr()
    before = bytes(bus.memory(0x50)[:RECORD_SIZE])
    assert main(["cal", "ice", "--reading", "1.000"], bus=bus) == 1
    captured = capsys.readouterr()
    assert "replacing ice reading 1.8750 C with 1.0000 C" in captured.out
    assert "aborted" in captured.out
    assert bytes(bus.memory(0x50)[:RECORD_SIZE]) == before
