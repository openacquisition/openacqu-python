"""Thermocouple calibration record stored in the 24AA025E48 user area.

The record lives at EEPROM 0x00 and is 48 bytes. Ice and boiling points are
written at different times. Offset and slope are stored only when both points
are present.

.. code-block:: text

    T_mdeg = offset_mdeg + round(slope_ppm * reading_mdeg / 1_000_000)
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from datetime import datetime, timezone

from openacqu.chips.eeprom_24aa025e48 import EEPROM24AA025E48

RECORD_OFFSET = 0x00
RECORD_SIZE = 48
MAGIC = b"OCAL"
VERSION = 1
BODY_LENGTH = 36

FLAG_ICE = 0x01
FLAG_BOIL = 0x02
FLAG_COEFFICIENTS = 0x04
_FLAG_MASK = FLAG_ICE | FLAG_BOIL | FLAG_COEFFICIENTS

# CRC-16/CCITT-FALSE covers bytes 0x00-0x2B. The CRC is stored at 0x2C.
_PREFIX = struct.Struct("<4sBBHiiIiiiiII")
_CRC = struct.Struct("<H")

_INT32_MIN = -2_147_483_648
_INT32_MAX = 2_147_483_647
_UINT32_MAX = 0xFFFF_FFFF

READING_TOLERANCE_MDEG = 5_000
ICE_TRUE_MIN_MDEG = -5_000
ICE_TRUE_MAX_MDEG = 5_000
PRESSURE_MIN_KPA = 30.0
PRESSURE_MAX_KPA = 110.0
MIN_SPAN_MDEG = 10_000

# Clausius-Clapeyron about the 100 °C / 101.325 kPa point.
_BOIL_T_K = 373.15
_BOIL_P_PA = 101_325.0
_GAS_R = 8.314
_LATENT_J_PER_MOL = 40_660.0

_PPM = 1_000_000


class CalibrationCorrupt(ValueError):
    """A calibration record has the magic bytes but cannot be trusted."""


@dataclass(frozen=True)
class CalibrationRecord:
    """One packed calibration record.

    Temperatures are millidegrees Celsius. Pressure is pascals. Times are
    Unix seconds. Absent points are stored as zero; the flags say which
    fields are meaningful.
    """

    flags: int
    ice_reading_mdeg: int
    boil_reading_mdeg: int
    pressure_pa: int
    ice_true_mdeg: int
    boil_true_mdeg: int
    offset_mdeg: int
    slope_ppm: int
    ice_at: int
    boil_at: int

    @property
    def ice_present(self) -> bool:
        return bool(self.flags & FLAG_ICE)

    @property
    def boil_present(self) -> bool:
        return bool(self.flags & FLAG_BOIL)

    @property
    def coefficients_valid(self) -> bool:
        return bool(self.flags & FLAG_COEFFICIENTS)


def format_c(mdeg: int) -> str:
    """Format millidegrees as a °C string with four decimal places."""
    return f"{mdeg / 1000:.4f}"


def format_unix(timestamp: int) -> str:
    """Format a Unix second as UTC ``YYYY-MM-DDTHH:MM:SSZ``."""
    return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def c_to_mdeg(value: float) -> int:
    """Round a Celsius temperature to integer millidegrees."""
    if not math.isfinite(value):
        raise ValueError("temperature must be finite")
    scaled = value * 1000.0
    if not math.isfinite(scaled):
        raise ValueError("temperature does not fit in the calibration record")
    return int(round(scaled))


def boiling_point_c(pressure_kpa: float) -> float:
    """Boiling point of water at an absolute pressure, in °C.

    ``pressure_kpa`` is station pressure. The result is 100 °C at 101.325 kPa.
    """
    if not math.isfinite(pressure_kpa) or pressure_kpa <= 0:
        raise ValueError("pressure must be > 0 kPa")
    pressure_pa = pressure_kpa * 1000.0
    inv = (1.0 / _BOIL_T_K) - math.log(pressure_pa / _BOIL_P_PA) * (
        _GAS_R / _LATENT_J_PER_MOL
    )
    if inv <= 0:
        raise ValueError("pressure is outside the boiling-point formula")
    return (1.0 / inv) - 273.15


def crc16_ccitt_false(data: bytes) -> int:
    """CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, no reflection, xorout 0)."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def pack(record: CalibrationRecord) -> bytes:
    """Serialize a record to 48 bytes."""
    _require_u8("flags", record.flags)
    for name, value in (
        ("ice reading", record.ice_reading_mdeg),
        ("boiling reading", record.boil_reading_mdeg),
        ("ice true temperature", record.ice_true_mdeg),
        ("boiling true temperature", record.boil_true_mdeg),
        ("offset", record.offset_mdeg),
        ("slope", record.slope_ppm),
    ):
        _require_i32(name, value)
    _require_u32("pressure", record.pressure_pa)
    _require_u32("ice time", record.ice_at)
    _require_u32("boil time", record.boil_at)
    prefix = _PREFIX.pack(
        MAGIC,
        VERSION,
        record.flags,
        BODY_LENGTH,
        record.ice_reading_mdeg,
        record.boil_reading_mdeg,
        record.pressure_pa,
        record.ice_true_mdeg,
        record.boil_true_mdeg,
        record.offset_mdeg,
        record.slope_ppm,
        record.ice_at,
        record.boil_at,
    )
    return prefix + _CRC.pack(crc16_ccitt_false(prefix)) + b"\x00\x00"


def unpack(data: bytes) -> CalibrationRecord | None:
    """Decode a record.

    Returns ``None`` when the magic bytes are absent (blank or other data).
    Raises :class:`CalibrationCorrupt` when the magic matches but the version,
    length, flags, CRC, or padding does not.
    """
    if len(data) != RECORD_SIZE:
        raise CalibrationCorrupt("calibration record is corrupt; run cal clear")
    if data[:4] != MAGIC:
        return None
    prefix = data[: _PREFIX.size]
    (crc,) = _CRC.unpack_from(data, _PREFIX.size)
    if crc16_ccitt_false(prefix) != crc or data[RECORD_SIZE - 2 :] != b"\x00\x00":
        raise CalibrationCorrupt("calibration record is corrupt; run cal clear")
    (
        _magic,
        version,
        flags,
        body_len,
        ice_reading,
        boil_reading,
        pressure,
        ice_true,
        boil_true,
        offset,
        slope,
        ice_at,
        boil_at,
    ) = _PREFIX.unpack(prefix)
    if version != VERSION or body_len != BODY_LENGTH or flags & ~_FLAG_MASK:
        raise CalibrationCorrupt("calibration record is corrupt; run cal clear")
    record = CalibrationRecord(
        flags=flags,
        ice_reading_mdeg=ice_reading,
        boil_reading_mdeg=boil_reading,
        pressure_pa=pressure,
        ice_true_mdeg=ice_true,
        boil_true_mdeg=boil_true,
        offset_mdeg=offset,
        slope_ppm=slope,
        ice_at=ice_at,
        boil_at=boil_at,
    )
    if record.coefficients_valid and not (record.ice_present and record.boil_present):
        raise CalibrationCorrupt("calibration record is corrupt; run cal clear")
    return record


def read_record(eeprom: EEPROM24AA025E48) -> CalibrationRecord | None:
    """Read the record at :data:`RECORD_OFFSET`. Blank storage returns ``None``."""
    return unpack(eeprom.read(RECORD_OFFSET, RECORD_SIZE))


def write_record(eeprom: EEPROM24AA025E48, record: CalibrationRecord) -> None:
    """Write the record at :data:`RECORD_OFFSET`."""
    eeprom.write(RECORD_OFFSET, pack(record))


def erase_record(eeprom: EEPROM24AA025E48) -> None:
    """Erase the 48-byte record back to 0xFF. Bytes after it are left alone."""
    eeprom.write(RECORD_OFFSET, bytes([0xFF]) * RECORD_SIZE)


def apply_hot_junction_c(record: CalibrationRecord | None, reading_c: float) -> float:
    """Apply a complete calibration to a raw hot-junction reading.

    Missing or incomplete records leave ``reading_c`` unchanged. Cold-junction
    temperatures must not be passed through this helper.
    """
    if record is None or not record.coefficients_valid:
        return reading_c
    reading_mdeg = c_to_mdeg(reading_c)
    corrected_mdeg = record.offset_mdeg + _div_round(
        record.slope_ppm * reading_mdeg, _PPM
    )
    return corrected_mdeg / 1000.0


def update_ice(
    existing: CalibrationRecord | None,
    *,
    reading_c: float,
    true_c: float,
    at: int,
    force: bool,
) -> CalibrationRecord:
    """Return a record with the ice point set. The boiling point is preserved."""
    reading_mdeg = c_to_mdeg(reading_c)
    true_mdeg = c_to_mdeg(true_c)
    _check_ice(true_mdeg, reading_mdeg, force=force)
    return _assemble(
        ice_reading_mdeg=reading_mdeg,
        ice_true_mdeg=true_mdeg,
        ice_at=at,
        boil_reading_mdeg=existing.boil_reading_mdeg if existing and existing.boil_present else 0,
        boil_true_mdeg=existing.boil_true_mdeg if existing and existing.boil_present else 0,
        pressure_pa=existing.pressure_pa if existing and existing.boil_present else 0,
        boil_at=existing.boil_at if existing and existing.boil_present else 0,
        ice=True,
        boil=bool(existing and existing.boil_present),
    )


def update_boil(
    existing: CalibrationRecord | None,
    *,
    reading_c: float,
    pressure_kpa: float,
    true_c: float | None,
    at: int,
    force: bool,
) -> CalibrationRecord:
    """Return a record with the boiling point set. The ice point is preserved.

    ``true_c`` replaces the boiling temperature computed from ``pressure_kpa``.
    The measured pressure is still stored.
    """
    if not math.isfinite(pressure_kpa) or pressure_kpa <= 0:
        raise ValueError("pressure must be > 0 kPa")
    pressure_pa = int(round(pressure_kpa * 1000.0))
    _require_u32("pressure", pressure_pa)
    stored_kpa = pressure_pa / 1000.0
    formula_mdeg = c_to_mdeg(boiling_point_c(stored_kpa))
    true_mdeg = formula_mdeg if true_c is None else c_to_mdeg(true_c)
    reading_mdeg = c_to_mdeg(reading_c)
    _check_boil(
        stored_kpa,
        true_mdeg,
        formula_mdeg,
        reading_mdeg,
        true_was_overridden=true_c is not None,
        force=force,
    )
    return _assemble(
        ice_reading_mdeg=existing.ice_reading_mdeg if existing and existing.ice_present else 0,
        ice_true_mdeg=existing.ice_true_mdeg if existing and existing.ice_present else 0,
        ice_at=existing.ice_at if existing and existing.ice_present else 0,
        boil_reading_mdeg=reading_mdeg,
        boil_true_mdeg=true_mdeg,
        pressure_pa=pressure_pa,
        boil_at=at,
        ice=bool(existing and existing.ice_present),
        boil=True,
    )


def _check_ice(true_mdeg: int, reading_mdeg: int, *, force: bool) -> None:
    if force:
        return
    if not ICE_TRUE_MIN_MDEG <= true_mdeg <= ICE_TRUE_MAX_MDEG:
        raise ValueError(
            f"ice true temperature {format_c(true_mdeg)} C is outside -5 to 5 C; "
            "pass --force to store it"
        )
    if abs(reading_mdeg - true_mdeg) > READING_TOLERANCE_MDEG:
        raise ValueError(
            f"ice reading {format_c(reading_mdeg)} C differs from true "
            f"{format_c(true_mdeg)} C by more than 5 C; pass --force to store it"
        )


def _check_boil(
    pressure_kpa: float,
    true_mdeg: int,
    formula_mdeg: int,
    reading_mdeg: int,
    *,
    true_was_overridden: bool,
    force: bool,
) -> None:
    if force:
        return
    if not PRESSURE_MIN_KPA <= pressure_kpa <= PRESSURE_MAX_KPA:
        raise ValueError(
            f"pressure {pressure_kpa:.3f} kPa is outside 30 to 110 kPa; "
            "pass --force to store it"
        )
    if true_was_overridden and abs(true_mdeg - formula_mdeg) > READING_TOLERANCE_MDEG:
        raise ValueError(
            f"true temperature {format_c(true_mdeg)} C differs from the pressure "
            f"boiling point {format_c(formula_mdeg)} C by more than 5 C; "
            "pass --force to store it"
        )
    if abs(reading_mdeg - true_mdeg) > READING_TOLERANCE_MDEG:
        raise ValueError(
            f"boiling reading {format_c(reading_mdeg)} C differs from true "
            f"{format_c(true_mdeg)} C by more than 5 C; pass --force to store it"
        )


def _assemble(
    *,
    ice_reading_mdeg: int,
    ice_true_mdeg: int,
    ice_at: int,
    boil_reading_mdeg: int,
    boil_true_mdeg: int,
    pressure_pa: int,
    boil_at: int,
    ice: bool,
    boil: bool,
) -> CalibrationRecord:
    flags = 0
    offset = 0
    slope = 0
    if ice:
        flags |= FLAG_ICE
    if boil:
        flags |= FLAG_BOIL
    if ice and boil:
        offset, slope = _coefficients(
            ice_reading_mdeg,
            ice_true_mdeg,
            boil_reading_mdeg,
            boil_true_mdeg,
        )
        flags |= FLAG_COEFFICIENTS
    return CalibrationRecord(
        flags=flags,
        ice_reading_mdeg=ice_reading_mdeg if ice else 0,
        boil_reading_mdeg=boil_reading_mdeg if boil else 0,
        pressure_pa=pressure_pa if boil else 0,
        ice_true_mdeg=ice_true_mdeg if ice else 0,
        boil_true_mdeg=boil_true_mdeg if boil else 0,
        offset_mdeg=offset,
        slope_ppm=slope,
        ice_at=ice_at if ice else 0,
        boil_at=boil_at if boil else 0,
    )


def _coefficients(
    ice_reading_mdeg: int,
    ice_true_mdeg: int,
    boil_reading_mdeg: int,
    boil_true_mdeg: int,
) -> tuple[int, int]:
    span = boil_reading_mdeg - ice_reading_mdeg
    if span == 0:
        raise ValueError("ice and boiling readings are equal; slope is undefined")
    if abs(span) < MIN_SPAN_MDEG:
        raise ValueError(
            f"ice and boiling readings differ by {format_c(abs(span))} C, "
            "under the 10 C minimum"
        )
    slope_ppm = _div_round((boil_true_mdeg - ice_true_mdeg) * _PPM, span)
    offset_mdeg = ice_true_mdeg - _div_round(slope_ppm * ice_reading_mdeg, _PPM)
    _require_i32("slope", slope_ppm)
    _require_i32("offset", offset_mdeg)
    return offset_mdeg, slope_ppm


def _div_round(numer: int, denom: int) -> int:
    """Divide and round half away from zero."""
    if denom < 0:
        numer, denom = -numer, -denom
    if numer >= 0:
        return (numer + denom // 2) // denom
    return -((-numer + denom // 2) // denom)


def _require_i32(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{name} must be an int")
    if value < _INT32_MIN or value > _INT32_MAX:
        raise ValueError(f"{name} does not fit in the calibration record")


def _require_u32(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{name} must be an int")
    if value < 0 or value > _UINT32_MAX:
        raise ValueError(f"{name} does not fit in the calibration record")


def _require_u8(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{name} must be an int")
    if value < 0 or value > 0xFF:
        raise ValueError(f"{name} does not fit in the calibration record")
