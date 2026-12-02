"""Protocol constants, enums and lookup tables for the Cambridge Audio Azur
640R RS-232 serial control protocol.

Protocol: Azur 640R Serial Control Protocol V1.13.
    #<group>,<number>[,<data>]<CR>
Replies echo back as #<reply_group>,<number>[,<data>]<CR>, where reply_group
is the command group + 5, except group 11 which is a fixed error-reply group
with no correlation to the command that triggered it.

Group 2's "Input Select" command and its group-7 reply use *different*
numeric codes for the same source (Tuner is command-code 00 but reply-code
9, and every other source shifts by one) -- modelled below as two separate
lookup tables, never derived from one another.
"""

from __future__ import annotations

import re
from enum import Enum
from typing import Any

BAUD_RATE = 9600

ERROR_GROUP = 11
REPLY_GROUP_OFFSET = 5

DEFAULT_TIMEOUT = 3.0
IDEMPOTENT_RETRIES = 8
RETRY_DELAY = 0.3

REPLY_RE = re.compile(r"^#(\d{1,2}),(\d{1,2})(?:,(.*))?$")

# Commands whose reply data has a known fixed shape, keyed by "group,number"
# exactly as sent. Anything not listed here accepts any data (free text,
# dynamic enumerations, etc).
FIXED_DATA_PATTERNS: dict[str, re.Pattern[str]] = {
    "1,01": re.compile(r"[01]"),          # power: 0=standby, 1=on
    "1,11": re.compile(r"0?[01]"),        # mute: 0/00=off, 1/01=on
    "1,02": re.compile(r"-?\d{1,2}"),     # volume up -> resulting dB
    "1,03": re.compile(r"-?\d{1,2}"),     # volume down -> resulting dB
    "1,04": re.compile(r"[+-]?\d{1,2}"),  # bass up -> resulting dB (verified: positive values use a literal '+')
    "1,05": re.compile(r"[+-]?\d{1,2}"),  # bass down -> resulting dB
    "1,06": re.compile(r"[+-]?\d{1,2}"),  # treble up -> resulting dB
    "1,07": re.compile(r"[+-]?\d{1,2}"),  # treble down -> resulting dB
    "1,10": re.compile(r"\d{1,2}"),       # LFE trim: 0..10 (magnitude of -dB)
    "2,01": re.compile(r"\d{1,2}"),       # input select: reply-coded 1..10 (verified zero-padded)
    "1,12": re.compile(r"0?[0-4]"),       # dynamic range: 0..4
    "2,04": re.compile(r"0?[01]"),        # input mode: 0=analogue, 1=digital
    "2,05": re.compile(r"0?[0-2]"),       # video source: 0=S-Video,1=Component,2=Composite
    "3,01": re.compile(r"0?[01]"),        # tuner stereo/mono
    "3,06": re.compile(r"0?[1-3]"),       # tuner mode
    "3,09": re.compile(r"0?[01]"),        # tuner band: 0=FM, 1=AM
    "3,10": re.compile(r"\d{1,2}"),       # tuner PTY select: 1..15
    "3,13": re.compile(r"0?[1-5]"),       # tuner display mode: 1..5
    "3,16": re.compile(r"\d{1,2}"),       # tuner current PTY: 0..15
    "4,01": re.compile(r"0?[01]"),        # stereo (+SW)
}


class InputSource(Enum):
    """Selectable Azur 640R input sources.

    Command code 09 ("####"/reserved in the protocol doc) has no member here
    and must never be offered as selectable.
    """

    TUNER = "tuner"
    DVD = "dvd"
    VIDEO1 = "video1"
    VIDEO2 = "video2"
    VIDEO3 = "video3"
    REC1 = "rec1"
    AUX = "aux"
    CD = "cd"
    REC2 = "rec2"
    DIRECT_7_1 = "direct_7_1"


# Group 2, command 01 "Input Select": command-code -> InputSource.
SOURCE_COMMAND_CODE: dict[str, InputSource] = {
    "00": InputSource.TUNER,
    "01": InputSource.DVD,
    "02": InputSource.VIDEO1,
    "03": InputSource.VIDEO2,
    "04": InputSource.VIDEO3,
    "05": InputSource.REC1,
    "06": InputSource.AUX,
    "07": InputSource.CD,
    "08": InputSource.REC2,
    "10": InputSource.DIRECT_7_1,
}

# Group 7, reply to command 01: reply-code -> InputSource. Deliberately a
# SEPARATE table -- Tuner moves from command-code 00 to reply-code 9, and
# every other source shifts by one. Do not try to derive one from the other.
# Int-keyed (not str) -- verified against real hardware that this reply is
# zero-padded ("01", "06", ...), which a str-keyed table would never match.
SOURCE_REPLY_CODE: dict[int, InputSource] = {
    1: InputSource.DVD,
    2: InputSource.VIDEO1,
    3: InputSource.VIDEO2,
    4: InputSource.VIDEO3,
    5: InputSource.REC1,
    6: InputSource.AUX,
    7: InputSource.CD,
    8: InputSource.REC2,
    9: InputSource.TUNER,
    10: InputSource.DIRECT_7_1,
}

SOURCE_TO_COMMAND_CODE: dict[InputSource, str] = {
    v: k for k, v in SOURCE_COMMAND_CODE.items()
}


class VideoSourceType(Enum):
    """Group 2, command 05 "Set Video Source"."""

    S_VIDEO = "s_video"
    COMPONENT = "component"
    COMPOSITE = "composite"


VIDEO_SOURCE_TYPE_CODE: dict[int, VideoSourceType] = {
    0: VideoSourceType.S_VIDEO,
    1: VideoSourceType.COMPONENT,
    2: VideoSourceType.COMPOSITE,
}
VIDEO_SOURCE_TYPE_TO_CODE: dict[VideoSourceType, int] = {
    v: k for k, v in VIDEO_SOURCE_TYPE_CODE.items()
}


class TunerBand(Enum):
    """Group 3, command 09 "Tuner Band"."""

    FM = "fm"
    AM = "am"


TUNER_BAND_CODE: dict[int, TunerBand] = {0: TunerBand.FM, 1: TunerBand.AM}
TUNER_BAND_TO_CODE: dict[TunerBand, int] = {v: k for k, v in TUNER_BAND_CODE.items()}


class TunerMode(Enum):
    """Group 3, command 06 "Tuner Mode" -- what commands 04/05 ("Up"/"Down") do."""

    FREQUENCY = "frequency"
    SEARCH = "search"
    PRESET = "preset"


TUNER_MODE_CODE: dict[int, TunerMode] = {
    1: TunerMode.FREQUENCY,
    2: TunerMode.SEARCH,
    3: TunerMode.PRESET,
}
TUNER_MODE_TO_CODE: dict[TunerMode, int] = {v: k for k, v in TUNER_MODE_CODE.items()}


class TunerDisplayMode(Enum):
    """Group 3, command 13 "Tuner Display mode"."""

    FREQUENCY = "frequency"
    PROGRAM_NAME = "program_name"
    PROGRAM_TYPE = "program_type"
    CLOCK_TIME = "clock_time"
    RADIOTEXT = "radiotext"


TUNER_DISPLAY_MODE_CODE: dict[int, TunerDisplayMode] = {
    1: TunerDisplayMode.FREQUENCY,
    2: TunerDisplayMode.PROGRAM_NAME,
    3: TunerDisplayMode.PROGRAM_TYPE,
    4: TunerDisplayMode.CLOCK_TIME,
    5: TunerDisplayMode.RADIOTEXT,
}
TUNER_DISPLAY_MODE_TO_CODE: dict[TunerDisplayMode, int] = {
    v: k for k, v in TUNER_DISPLAY_MODE_CODE.items()
}


class ProgramType(Enum):
    """RDS Program Type (PTY), shared by the "select a PTY to search for"
    (group 3, command 10; codes 1-15) and "get the currently playing
    program's PTY" (group 8, command 16; codes 0-15, 0 = no PTY) commands."""

    NEWS = "news"
    AFFAIRS = "affairs"
    INFO = "info"
    SPORT = "sport"
    EDUCATE = "educate"
    DRAMA = "drama"
    CULTURE = "culture"
    SCIENCE = "science"
    VARIED = "varied"
    POP = "pop"
    ROCK = "rock"
    MOR = "mor"
    LIGHT = "light"
    CLASSICS = "classics"
    OTHER = "other"


# Codes 1-15 are shared by both the "select" and "current" commands; code 0
# ("No PTY") only ever appears in a "current PTY" reply, never selectable.
PROGRAM_TYPE_CODE: dict[int, ProgramType] = {
    1: ProgramType.NEWS,
    2: ProgramType.AFFAIRS,
    3: ProgramType.INFO,
    4: ProgramType.SPORT,
    5: ProgramType.EDUCATE,
    6: ProgramType.DRAMA,
    7: ProgramType.CULTURE,
    8: ProgramType.SCIENCE,
    9: ProgramType.VARIED,
    10: ProgramType.POP,
    11: ProgramType.ROCK,
    12: ProgramType.MOR,
    13: ProgramType.LIGHT,
    14: ProgramType.CLASSICS,
    15: ProgramType.OTHER,
}
PROGRAM_TYPE_TO_CODE: dict[ProgramType, int] = {
    v: k for k, v in PROGRAM_TYPE_CODE.items()
}


def strip_ws(text: str | None) -> str:
    """Remove ALL whitespace, not just leading/trailing. Verified against
    real hardware that numeric replies use a fixed-width, sign-padded field
    where the padding space can be INSIDE the value -- a single-digit
    negative like -2 is sent as "- 2" (sign, then a padding space, then the
    digit), not "-2". Never apply this to a free-text field (station name)."""
    return "".join((text or "").split())


def code_lookup(table: dict[int, Any], raw: str | None) -> Any | None:
    """Look up a reply's numeric code in an int-keyed table. Handles the
    protocol's inconsistent zero-padding (e.g. "2" and "02" both mean 2)."""
    text = strip_ws(raw)
    if not text.isdigit():
        return None
    return table.get(int(text))


def clean_mode(data: str | None) -> str | None:
    text = (data or "").strip()
    if not text or text.upper() == "MODE UNAVAILABLE":
        return None
    return text


def format_frequency(raw: str | None, band: TunerBand | None) -> str | None:
    """FM echoes frequency as plain digits with an implied 2-digit decimal
    part (e.g. "09525" -> "95.25" MHz). Verified against real hardware that
    AM does NOT share this convention -- it's a plain whole-number kHz value
    (e.g. "00522" -> "522" kHz), so this must know which band it's for.
    `band=None` (not yet known) falls back to the FM/doc-documented format."""
    digits = (raw or "").strip()
    if not digits.isdigit():
        return digits or None
    if band is TunerBand.AM:
        return digits.lstrip("0") or "0"
    whole, frac = digits[:-2].lstrip("0") or "0", digits[-2:].rjust(2, "0")
    return f"{whole}.{frac}"
