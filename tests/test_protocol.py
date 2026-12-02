from __future__ import annotations

import pytest

from cambridgeaudio_rs232.const import (
    FIXED_DATA_PATTERNS,
    PROGRAM_TYPE_CODE,
    SOURCE_COMMAND_CODE,
    SOURCE_REPLY_CODE,
    SOURCE_TO_COMMAND_CODE,
    InputSource,
    TunerBand,
    code_lookup,
    format_frequency,
    strip_ws,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("- 2", "-2"),
        (" 5", "5"),
        ("05", "05"),
        (None, ""),
        ("", ""),
    ],
)
def test_strip_ws(raw: str | None, expected: str) -> None:
    assert strip_ws(raw) == expected


def test_code_lookup_handles_zero_padding() -> None:
    assert code_lookup(PROGRAM_TYPE_CODE, "2") is code_lookup(PROGRAM_TYPE_CODE, "02")


def test_code_lookup_returns_none_for_non_digit() -> None:
    assert code_lookup(PROGRAM_TYPE_CODE, "MODE UNAVAILABLE") is None


@pytest.mark.parametrize(
    ("raw", "band", "expected"),
    [
        ("09525", None, "95.25"),
        ("09525", TunerBand.FM, "95.25"),
        ("00522", TunerBand.AM, "522"),
        ("00000", TunerBand.FM, "0.00"),
    ],
)
def test_format_frequency(raw: str, band: TunerBand | None, expected: str) -> None:
    assert format_frequency(raw, band) == expected


def test_source_command_and_reply_tables_cover_same_sources() -> None:
    assert set(SOURCE_COMMAND_CODE.values()) == set(SOURCE_REPLY_CODE.values()) == set(InputSource)


def test_source_to_command_code_is_the_inverse_mapping() -> None:
    for code, source in SOURCE_COMMAND_CODE.items():
        assert SOURCE_TO_COMMAND_CODE[source] == code


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("1,01", "1"),
        ("1,11", "01"),
        ("1,04", "+02"),
        ("1,04", "-02"),
        ("2,01", "09"),
    ],
)
def test_fixed_data_patterns_accept_documented_shapes(key: str, value: str) -> None:
    assert FIXED_DATA_PATTERNS[key].fullmatch(value)
