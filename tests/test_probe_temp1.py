"""Unit tests for ProbeTemp1 composition."""

from __future__ import annotations

import pytest

from openacqu import ProbeTemp1
from openacqu.calibration import (
    CalibrationCorrupt,
    pack,
    update_boil,
    update_ice,
    write_record,
)
from openacqu.chips.eeprom_24aa025e48 import EEPROM24AA025E48
from openacqu.chips.mcp9600 import DEFAULT_ADDRESS, ThermocoupleType
from openacqu.transport.fake import FakeI2CBus


def _write_complete_cal(bus: FakeI2CBus) -> None:
    EEPROM24AA025E48.write_cycle_s = 0
    record = update_boil(
        update_ice(None, reading_c=1.875, true_c=0.0, at=1, force=False),
        reading_c=100.0,
        pressure_kpa=101.325,
        true_c=100.0,
        at=2,
        force=False,
    )
    write_record(EEPROM24AA025E48(bus), record)


def test_probe_temp1_uses_injected_bus() -> None:
    bus = FakeI2CBus()
    memory = bus.memory(DEFAULT_ADDRESS)
    memory[0x00:0x02] = bytes([0x01, 0x00])  # 16.0 °C

    probe = ProbeTemp1(bus)
    assert probe.temperature_c == 16.0
    assert probe.thermocouple.hot_junction_c == 16.0


def test_probe_temp1_custom_address() -> None:
    bus = FakeI2CBus()
    memory = bus.memory(0x67)
    memory[0x00:0x02] = bytes([0x00, 0x40])  # 4.0 °C

    probe = ProbeTemp1(bus, mcp9600_address=0x67)
    assert probe.thermocouple.address == 0x67
    assert probe.temperature_c == 4.0


def test_configure_thermocouple_via_model() -> None:
    bus = FakeI2CBus()
    probe = ProbeTemp1(bus)
    bus.memory(DEFAULT_ADDRESS)[0x05] = 0x00
    probe.thermocouple.thermocouple_type = ThermocoupleType.N
    probe.thermocouple.filter_coefficient = 3
    assert bus.memory(DEFAULT_ADDRESS)[0x05] == ((ThermocoupleType.N << 4) | 0x03)


def test_probe_temp1_applies_calibration() -> None:
    bus = FakeI2CBus()
    _write_complete_cal(bus)
    bus.memory(DEFAULT_ADDRESS)[0x00:0x02] = bytes([0x00, 0x1E])  # 1.875 °C
    bus.memory(DEFAULT_ADDRESS)[0x04] = 0x40

    probe = ProbeTemp1(bus)
    assert probe.thermocouple.hot_junction_c == 1.875
    assert probe.temperature_c == pytest.approx(0.0, abs=0.001)
    assert probe.read_hot_junction_c(wait=False, raw=True) == 1.875
    assert probe.read_hot_junction_c(wait=False) == pytest.approx(0.0, abs=0.001)


def test_probe_temp1_incomplete_calibration_stays_raw() -> None:
    bus = FakeI2CBus()
    EEPROM24AA025E48.write_cycle_s = 0
    write_record(
        EEPROM24AA025E48(bus),
        update_ice(None, reading_c=1.875, true_c=0.0, at=1, force=False),
    )
    bus.memory(DEFAULT_ADDRESS)[0x00:0x02] = bytes([0x00, 0x1E])
    probe = ProbeTemp1(bus)
    assert probe.temperature_c == 1.875


def test_probe_temp1_corrupt_calibration_errors_unless_raw() -> None:
    bus = FakeI2CBus()
    _write_complete_cal(bus)
    bus.memory(0x50)[8] ^= 0xFF
    bus.memory(DEFAULT_ADDRESS)[0x00:0x02] = bytes([0x01, 0x00])
    probe = ProbeTemp1(bus)
    with pytest.raises(CalibrationCorrupt):
        _ = probe.temperature_c
    assert probe.read_hot_junction_c(wait=False, raw=True) == 16.0
    bus.memory(0x50)[:48] = pack(
        update_boil(
            update_ice(None, reading_c=1.875, true_c=0.0, at=1, force=False),
            reading_c=100.0,
            pressure_kpa=101.325,
            true_c=100.0,
            at=2,
            force=False,
        )
    )
    assert probe.reload_calibration() is not None
