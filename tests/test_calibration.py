"""Calibration record tests (no hardware)."""

from __future__ import annotations

import pytest

from openacqu.calibration import (
    FLAG_BOIL,
    FLAG_COEFFICIENTS,
    FLAG_ICE,
    CalibrationCorrupt,
    apply_hot_junction_c,
    boiling_point_c,
    crc16_ccitt_false,
    format_unix,
    pack,
    unpack,
    update_boil,
    update_ice,
)


def test_crc16_ccitt_false_vector() -> None:
    assert crc16_ccitt_false(b"123456789") == 0x29B1


def test_boiling_point_reference_and_edges() -> None:
    assert boiling_point_c(101.325) == pytest.approx(100.0)
    assert boiling_point_c(30) == pytest.approx(68.291117, abs=1e-5)
    assert boiling_point_c(110) == pytest.approx(102.353601, abs=1e-5)


def test_record_layout_roundtrip() -> None:
    record = update_boil(
        update_ice(None, reading_c=1.875, true_c=0.0, at=10, force=False),
        reading_c=100.0,
        pressure_kpa=101.325,
        true_c=100.0,
        at=20,
        force=False,
    )
    raw = pack(record)
    assert len(raw) == 48
    assert raw[:4] == b"OCAL"
    assert raw[4] == 1
    assert raw[5] == FLAG_ICE | FLAG_BOIL | FLAG_COEFFICIENTS
    assert int.from_bytes(raw[6:8], "little") == 36
    assert int.from_bytes(raw[8:12], "little", signed=True) == 1875
    assert int.from_bytes(raw[12:16], "little", signed=True) == 100_000
    assert int.from_bytes(raw[16:20], "little") == 101_325
    assert int.from_bytes(raw[20:24], "little", signed=True) == 0
    assert int.from_bytes(raw[24:28], "little", signed=True) == 100_000
    assert int.from_bytes(raw[36:40], "little") == 10
    assert int.from_bytes(raw[40:44], "little") == 20
    assert raw[46:48] == b"\x00\x00"
    assert unpack(raw) == record


def test_coefficients_map_the_two_points() -> None:
    record = update_boil(
        update_ice(None, reading_c=1.875, true_c=0.0, at=1, force=False),
        reading_c=100.0,
        pressure_kpa=101.325,
        true_c=100.0,
        at=2,
        force=False,
    )
    span = 100_000 - 1875
    slope = (100_000 * 1_000_000 + span // 2) // span
    offset = -((slope * 1875 + 500_000) // 1_000_000)
    assert record.slope_ppm == slope
    assert record.offset_mdeg == offset

    def apply(reading: int) -> int:
        return offset + (slope * reading + 500_000) // 1_000_000

    assert abs(apply(1875) - 0) <= 1
    assert abs(apply(100_000) - 100_000) <= 1


def test_blank_and_corrupt_records() -> None:
    assert unpack(bytes(48)) is None
    assert unpack(bytes([0xFF]) * 48) is None
    record = update_ice(None, reading_c=1.875, true_c=0.0, at=1, force=False)
    raw = bytearray(pack(record))
    raw[8] ^= 0xFF
    with pytest.raises(CalibrationCorrupt, match="cal clear"):
        unpack(bytes(raw))


def test_reading_and_pressure_windows() -> None:
    update_ice(None, reading_c=5.0, true_c=0.0, at=1, force=False)
    with pytest.raises(ValueError, match="more than 5 C"):
        update_ice(None, reading_c=5.001, true_c=0.0, at=1, force=False)
    with pytest.raises(ValueError, match="outside -5 to 5"):
        update_ice(None, reading_c=6.0, true_c=6.0, at=1, force=False)
    forced = update_ice(None, reading_c=22.0, true_c=0.0, at=1, force=True)
    assert forced.ice_reading_mdeg == 22_000

    update_boil(None, reading_c=68.291, pressure_kpa=30, true_c=None, at=1, force=False)
    update_boil(None, reading_c=102.354, pressure_kpa=110, true_c=None, at=1, force=False)
    with pytest.raises(ValueError, match="30 to 110"):
        update_boil(None, reading_c=100.0, pressure_kpa=1013, true_c=None, at=1, force=False)
    with pytest.raises(ValueError, match="pressure must be > 0"):
        update_boil(None, reading_c=100.0, pressure_kpa=0, true_c=None, at=1, force=True)
    stored = update_boil(
        None, reading_c=100.0, pressure_kpa=1013, true_c=None, at=1, force=True
    )
    assert stored.pressure_pa == 1_013_000


def test_short_span_is_refused_with_force() -> None:
    ice = update_ice(None, reading_c=20.0, true_c=0.0, at=1, force=True)
    with pytest.raises(ValueError, match="under the 10 C minimum"):
        update_boil(
            ice,
            reading_c=28.0,
            pressure_kpa=101.325,
            true_c=None,
            at=2,
            force=True,
        )
    with pytest.raises(ValueError, match="equal"):
        update_boil(
            ice,
            reading_c=20.0,
            pressure_kpa=101.325,
            true_c=None,
            at=2,
            force=True,
        )


def test_format_unix_epoch() -> None:
    assert format_unix(0) == "1970-01-01T00:00:00Z"


def test_apply_hot_junction_uses_coefficients() -> None:
    record = update_boil(
        update_ice(None, reading_c=1.875, true_c=0.0, at=1, force=False),
        reading_c=100.0,
        pressure_kpa=101.325,
        true_c=100.0,
        at=2,
        force=False,
    )
    assert apply_hot_junction_c(None, 1.875) == 1.875
    assert apply_hot_junction_c(record, 1.875) == pytest.approx(0.0, abs=0.001)
    assert apply_hot_junction_c(record, 100.0) == pytest.approx(100.0, abs=0.001)
    incomplete = update_ice(None, reading_c=1.875, true_c=0.0, at=1, force=False)
    assert apply_hot_junction_c(incomplete, 1.875) == 1.875
