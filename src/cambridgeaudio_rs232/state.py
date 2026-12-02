"""Last known Azur 640R receiver state."""

from __future__ import annotations

from dataclasses import dataclass

from .const import (
    InputSource,
    ProgramType,
    TunerBand,
    TunerDisplayMode,
    TunerMode,
    VideoSourceType,
)


@dataclass
class AzurState:
    """Last known receiver state. Every field starts unknown and is only
    ever set from a validated reply -- never guessed/synthesized, since the
    protocol is strictly command/reply with no unsolicited push."""

    power: bool | None = None
    volume_db: int | None = None  # -90 (mute) .. 0 (max); only known after a step
    muted: bool | None = None
    source: InputSource | None = None
    surround_mode: str | None = None
    dd_dts_mode: str | None = None
    sw_version: str | None = None
    protocol_version: str | None = None

    # Amplifier (group 1)
    bass_db: int | None = None  # -10..10; only known after a step
    treble_db: int | None = None  # -10..10; only known after a step
    sub_on: bool | None = None  # assumed-state: reply carries no data
    lfe_trim_db: int | None = None  # -10..0
    dynamic_range: int | None = None  # 0..4 (quarters, 0=off, 4=full)

    # Source (group 2)
    input_mode_digital: bool | None = None
    video_source_type: VideoSourceType | None = None

    # Audio processing (group 4)
    stereo_plus_sw: bool | None = None

    # Tuner (group 3)
    tuner_mono: bool | None = None
    tuner_band: TunerBand | None = None
    tuner_mode: TunerMode | None = None
    tuner_pty_select: ProgramType | None = None
    tuner_preset: int | None = None  # optimistic: no "current preset" query exists
    tuner_display_mode: TunerDisplayMode | None = None
    tuner_frequency: str | None = None  # "xxx.xx" MHz/kHz, as echoed by the device
    tuner_station_name: str | None = None
    tuner_pty_current: ProgramType | None = None  # None also means "no PTY"
