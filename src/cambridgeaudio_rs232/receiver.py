"""Async client for a Cambridge Audio Azur 640R AV receiver reached over its
RS-232 serial-control protocol, via `serialx`.

`port` is any URL/device string `serialx.open_serial_connection` accepts --
a local serial device (`/dev/ttyUSB0`, `COM3`), or an ESPHome serial-proxy
URL (e.g. `esphome-hass://...`) if the receiver is reached through a
Home Assistant Connect AUX-2's ESPHome native API serial passthrough. Any
authentication the transport needs (such as an ESPHome API encryption key)
is encoded in `port` itself and handled by `serialx` -- this library never
inspects or needs to know about it, but the port string may still embed a
secret in a query string, so it must never be logged or included verbatim
in a raised exception.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

import serialx

from .const import (
    BAUD_RATE,
    DEFAULT_TIMEOUT,
    ERROR_GROUP,
    FIXED_DATA_PATTERNS,
    IDEMPOTENT_RETRIES,
    REPLY_GROUP_OFFSET,
    REPLY_RE,
    RETRY_DELAY,
    InputSource,
    PROGRAM_TYPE_CODE,
    PROGRAM_TYPE_TO_CODE,
    ProgramType,
    SOURCE_COMMAND_CODE,
    SOURCE_REPLY_CODE,
    SOURCE_TO_COMMAND_CODE,
    TUNER_BAND_CODE,
    TUNER_BAND_TO_CODE,
    TUNER_DISPLAY_MODE_CODE,
    TUNER_DISPLAY_MODE_TO_CODE,
    TUNER_MODE_CODE,
    TUNER_MODE_TO_CODE,
    TunerBand,
    TunerDisplayMode,
    TunerMode,
    VIDEO_SOURCE_TYPE_CODE,
    VIDEO_SOURCE_TYPE_TO_CODE,
    VideoSourceType,
    clean_mode,
    code_lookup,
    format_frequency,
    strip_ws,
)
from .state import AzurState

_LOGGER = logging.getLogger(__name__)

StateCallback = Callable[[AzurState | None], None]


class AzurError(Exception):
    """Base error for this library."""


class AzurConnectionError(AzurError):
    """Raised on a transport-level failure (connect, disconnect mid-command)."""


class AzurProtocolError(AzurError):
    """Raised when a reply is malformed, or doesn't match the command sent."""


class AzurDeviceError(AzurProtocolError):
    """Raised when the device itself rejected the command (group 11 reply)."""


class AzurReceiver:
    """Talks to a Cambridge Audio Azur 640R over RS-232."""

    def __init__(self, port: str) -> None:
        self._port = port
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._lock = asyncio.Lock()
        self._state = AzurState()
        self._connected = False
        self._listeners: list[StateCallback] = []

    @property
    def state(self) -> AzurState:
        return self._state

    @property
    def connected(self) -> bool:
        return self._connected

    def subscribe(self, callback: StateCallback) -> Callable[[], None]:
        """Register a callback for state changes (``None`` means disconnected)."""
        self._listeners.append(callback)

        def _unsubscribe() -> None:
            self._listeners.remove(callback)

        return _unsubscribe

    def _notify(self, state: AzurState | None) -> None:
        for callback in list(self._listeners):
            try:
                callback(state)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Unhandled error in Azur 640R state listener")

    async def connect(self) -> None:
        """Open the serial connection. Never includes the raw underlying
        exception text in the raised error -- the port string may embed a
        transport secret (e.g. an ESPHome API encryption key) -- only the
        port with any query string stripped."""
        try:
            self._reader, self._writer = await serialx.open_serial_connection(
                url=self._port,
                baudrate=BAUD_RATE,
                bytesize=8,
                parity="N",
                stopbits=1,
            )
        except Exception as exc:  # noqa: BLE001
            safe_port = self._port.split("?", 1)[0]
            _LOGGER.debug("Connect to %s failed: %s", safe_port, type(exc).__name__)
            raise AzurConnectionError(f"Error connecting to {safe_port}") from None

        self._connected = True

    async def disconnect(self) -> None:
        if self._writer is not None:
            self._writer.close()
            try:
                await self._writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass
        self._reader = None
        self._writer = None
        was_connected = self._connected
        self._connected = False
        if was_connected:
            self._notify(None)

    async def _handle_disconnect(self) -> None:
        if self._writer is not None:
            self._writer.close()
        self._reader = None
        self._writer = None
        self._connected = False
        self._notify(None)

    async def _drain_stale(self) -> None:
        """Discard any bytes left over from a previous malformed/late reply
        so the next read can't be confused by stale data."""
        assert self._reader is not None
        while True:
            try:
                chunk = await asyncio.wait_for(self._reader.read(256), 0.01)
            except TimeoutError:
                return
            if not chunk:
                return

    async def _read_reply(self) -> str:
        assert self._reader is not None
        buf = await self._reader.readuntil(b"\r")
        return buf.decode("ascii", errors="replace").strip()

    @staticmethod
    def _validate_reply(
        expected_group: int,
        data_pattern: Any,
        reply: str,
    ) -> None:
        match = REPLY_RE.match(reply)
        if not match:
            raise AzurProtocolError(f"malformed reply: {reply!r}")

        reply_group = int(match.group(1))
        data = match.group(3)

        if reply_group == ERROR_GROUP:
            raise AzurDeviceError(f"device rejected command: {reply!r}")
        if reply_group != expected_group:
            raise AzurProtocolError(
                f"expected reply group {expected_group}, got {reply_group}: {reply!r}"
            )
        # Deliberately NOT validating reply_number against command_number: verified
        # against real hardware that "Get current DD/DTS mode" (4,05) consistently
        # replies with reply-number 03 (the DD/DTS cycle command's own number), not
        # 05 as the protocol doc implies -- a real firmware quirk, not line noise
        # (it was reproducible across all retry attempts). Group + data-shape
        # validation below is enough to reject stale/corrupted replies.
        if data_pattern is not None and not data_pattern.fullmatch(strip_ws(data)):
            raise AzurProtocolError(f"unexpected reply data: {reply!r}")

    async def async_send_command(
        self,
        command: str,
        *,
        idempotent: bool = True,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> str:
        """Send one "group,number[,data]" command and return the validated
        reply (without the leading '#' or trailing CR already stripped off).

        Idempotent commands (power, mute, source select, queries) are safe
        to retry blindly on a timeout or a malformed/mismatched reply.
        Non-idempotent commands (volume up/down) are only retried when the
        device itself explicitly rejected the command (a group-11 reply) --
        any ambiguous timeout or malformed reply is raised immediately
        instead of risking a blind retry double-stepping the volume.
        """
        if self._reader is None or self._writer is None or not self._connected:
            raise AzurConnectionError(f"not connected to {self._port.split('?', 1)[0]}")

        parts = command.split(",")
        command_group = int(parts[0])
        command_number = parts[1]
        expected_group = command_group + REPLY_GROUP_OFFSET
        data_pattern = FIXED_DATA_PATTERNS.get(f"{parts[0]},{command_number}")
        payload = f"#{command}\r".encode("ascii")

        # Non-idempotent commands still get a few attempts -- but only an
        # explicit group-11 rejection carries on to a retry (the
        # AzurDeviceError branch below never `break`s); an ambiguous
        # timeout/malformed reply still aborts immediately via that branch's
        # own `if not idempotent: break`.
        retries = IDEMPOTENT_RETRIES if idempotent else 3
        last_error: Exception | None = None

        async with self._lock:
            for attempt in range(1, retries + 1):
                await self._drain_stale()
                self._writer.write(payload)
                await self._writer.drain()

                try:
                    reply = await asyncio.wait_for(self._read_reply(), timeout)
                    self._validate_reply(expected_group, data_pattern, reply)
                except AzurDeviceError as exc:
                    last_error = exc
                except (TimeoutError, AzurProtocolError, asyncio.LimitOverrunError) as exc:
                    last_error = exc
                    if not idempotent:
                        break
                except (ConnectionResetError, BrokenPipeError, asyncio.IncompleteReadError):
                    await self._handle_disconnect()
                    raise AzurConnectionError(
                        f"connection to {self._port.split('?', 1)[0]} lost"
                    ) from None
                else:
                    return reply

                if attempt < retries:
                    await asyncio.sleep(RETRY_DELAY)

        assert last_error is not None
        raise last_error

    async def _send(
        self,
        command: str,
        *,
        idempotent: bool = True,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> str | None:
        reply = await self.async_send_command(command, idempotent=idempotent, timeout=timeout)
        match = REPLY_RE.match(reply)
        assert match is not None  # already validated by async_send_command
        return match.group(3)

    async def power_on(self) -> None:
        data = await self._send("1,01,1")
        self._state.power = (data or "").strip().endswith("1")
        self._notify(self._state)

    async def power_standby(self) -> None:
        data = await self._send("1,01,0")
        self._state.power = (data or "").strip().endswith("1")
        self._notify(self._state)

    async def volume_up(self) -> None:
        data = await self._send("1,02", idempotent=False)
        self._state.volume_db = int(strip_ws(data))
        self._notify(self._state)

    async def volume_down(self) -> None:
        data = await self._send("1,03", idempotent=False)
        self._state.volume_db = int(strip_ws(data))
        self._notify(self._state)

    async def set_volume(self, target_db: int) -> None:
        """Emulate an absolute set: the protocol only has step up/down, but
        each step reply echoes the resulting dB, so this walks toward the
        target one step at a time and stops early if a step doesn't move
        (the device clamped at its -90/-4 limit).

        Verified against real hardware: the OSD shows MIN at -90dB and MAX
        at -4dB, in 1dB steps -- 87 real positions. The loop is also
        hard-capped (not just relying on clamp-detection) since an
        unreachable target would otherwise oscillate forever between its
        two nearest neighbors.

        Each step command is non-idempotent (correctly -- a blind retry
        inside `volume_up`/`volume_down` itself could double-step), but a
        single step failing from line noise must not abort the whole walk
        -- the next loop iteration just re-reads state and re-decides
        direction, so it's safe to swallow one bad step and keep walking
        toward the target."""
        target_db = max(-90, min(-4, target_db))
        last_error: AzurProtocolError | None = None
        for _ in range(88):  # -90..-4 in steps of 1 is at most 86 transitions
            if self._state.volume_db == target_db:
                return
            before = self._state.volume_db
            if before is None:
                going_up = target_db >= -47  # midpoint of the -90..-4 range
            else:
                going_up = target_db > before
            try:
                await (self.volume_up() if going_up else self.volume_down())
            except AzurProtocolError as exc:
                last_error = exc
                continue
            if self._state.volume_db == before:
                return
        if self._state.volume_db != target_db and last_error is not None:
            raise last_error

    async def mute_on(self) -> None:
        data = await self._send("1,11,01")
        self._state.muted = (data or "").strip().endswith("1")
        self._notify(self._state)

    async def mute_off(self) -> None:
        data = await self._send("1,11,00")
        self._state.muted = (data or "").strip().endswith("1")
        self._notify(self._state)

    async def select_source(self, source: InputSource) -> None:
        command_code = SOURCE_TO_COMMAND_CODE[source]
        data = await self._send(f"2,01,{command_code}")
        reply_source = code_lookup(SOURCE_REPLY_CODE, data)
        self._state.source = reply_source if reply_source is not None else source
        self._notify(self._state)

    async def get_software_version(self) -> str | None:
        data = await self._send("5,01")
        version = (data or "").strip() or None
        self._state.sw_version = version
        self._notify(self._state)
        return version

    async def get_surround_mode(self) -> str | None:
        data = await self._send("4,04")
        mode = clean_mode(data)
        self._state.surround_mode = mode
        self._notify(self._state)
        return mode

    async def get_dd_dts_mode(self) -> str | None:
        data = await self._send("4,05")
        mode = clean_mode(data)
        self._state.dd_dts_mode = mode
        self._notify(self._state)
        return mode

    async def get_protocol_version(self) -> str | None:
        data = await self._send("5,02")
        version = (data or "").strip() or None
        self._state.protocol_version = version
        self._notify(self._state)
        return version

    # -- Group 1: remaining Amplifier commands ------------------------------

    async def bass_up(self) -> None:
        data = await self._send("1,04", idempotent=False)
        self._state.bass_db = int(strip_ws(data))
        self._notify(self._state)

    async def bass_down(self) -> None:
        data = await self._send("1,05", idempotent=False)
        self._state.bass_db = int(strip_ws(data))
        self._notify(self._state)

    async def set_bass(self, target_db: int) -> None:
        """Emulate an absolute set: the protocol only has step up/down, but
        each step reply echoes the resulting dB, so this walks toward the
        target one step at a time and stops early if a step doesn't move
        (the device clamped at its -10/10 limit).

        Verified against real hardware: each step is 2dB, not the 1dB the
        protocol doc's "-10 to 10" wording suggests, giving 11 real
        positions (-10, -8, ..., 8, 10). An odd `target_db` is rounded to
        the nearest reachable even value. The loop is also hard-capped
        (not just relying on the clamp-detection break) since an unrounded
        unreachable target would otherwise oscillate forever between its
        two nearest neighbors.

        Each step command is non-idempotent (correctly -- a blind retry
        inside `bass_up`/`bass_down` itself could double-step), but a
        single step failing from line noise (verified against real
        hardware: a corrupted reply byte, not a real rejection) must not
        abort the whole walk -- the next loop iteration just re-reads
        state and re-decides direction, so it's safe to swallow one bad
        step and keep walking toward the target."""
        target_db = max(-10, min(10, target_db))
        target_db -= target_db % 2  # round down to the nearest even step
        last_error: AzurProtocolError | None = None
        for _ in range(12):  # -10..10 in steps of 2 is at most 10 transitions
            if self._state.bass_db == target_db:
                return
            before = self._state.bass_db
            if before is None:
                going_up = target_db >= 0
            else:
                going_up = target_db > before
            try:
                await (self.bass_up() if going_up else self.bass_down())
            except AzurProtocolError as exc:
                last_error = exc
                continue
            if self._state.bass_db == before:
                return
        if self._state.bass_db != target_db and last_error is not None:
            raise last_error

    async def treble_up(self) -> None:
        data = await self._send("1,06", idempotent=False)
        self._state.treble_db = int(strip_ws(data))
        self._notify(self._state)

    async def treble_down(self) -> None:
        data = await self._send("1,07", idempotent=False)
        self._state.treble_db = int(strip_ws(data))
        self._notify(self._state)

    async def set_treble(self, target_db: int) -> None:
        """Same step-walking emulation as `set_bass` -- same 2dB-per-step,
        11-position hardware reality, same rounding, iteration cap, and
        one-bad-step tolerance."""
        target_db = max(-10, min(10, target_db))
        target_db -= target_db % 2
        last_error: AzurProtocolError | None = None
        for _ in range(12):
            if self._state.treble_db == target_db:
                return
            before = self._state.treble_db
            if before is None:
                going_up = target_db >= 0
            else:
                going_up = target_db > before
            try:
                await (self.treble_up() if going_up else self.treble_down())
            except AzurProtocolError as exc:
                last_error = exc
                continue
            if self._state.treble_db == before:
                return
        if self._state.treble_db != target_db and last_error is not None:
            raise last_error

    async def sub_on(self) -> None:
        await self._send("1,08")
        self._state.sub_on = True
        self._notify(self._state)

    async def sub_off(self) -> None:
        await self._send("1,09")
        self._state.sub_on = False
        self._notify(self._state)

    async def set_lfe_trim(self, trim_db: int) -> None:
        """`trim_db` is -10..0; the protocol encodes it as a 0..10 magnitude."""
        magnitude = abs(max(-10, min(0, trim_db)))
        data = await self._send(f"1,10,{magnitude:02d}")
        self._state.lfe_trim_db = -int(strip_ws(data) or "0")
        self._notify(self._state)

    async def set_dynamic_range(self, level: int) -> None:
        """`level` is 0..4 (quarters: 0=off/full range, 4=full compression)."""
        level = max(0, min(4, level))
        data = await self._send(f"1,12,{level:02d}")
        self._state.dynamic_range = int(strip_ws(data) or "0")
        self._notify(self._state)

    async def osd_on(self) -> None:
        await self._send("1,13")

    async def osd_off(self) -> None:
        await self._send("1,14")

    async def osd_up(self) -> None:
        await self._send("1,15", idempotent=False)

    async def osd_down(self) -> None:
        await self._send("1,16", idempotent=False)

    async def osd_left(self) -> None:
        await self._send("1,17", idempotent=False)

    async def osd_right(self) -> None:
        await self._send("1,18", idempotent=False)

    async def osd_enter(self) -> None:
        await self._send("1,19", idempotent=False)

    # -- Group 2: remaining Source commands ----------------------------------

    async def input_select_up(self) -> None:
        """No reply data -- unlike `select_source`, this cannot update
        `state.source`, which is left stale after this call."""
        await self._send("2,02", idempotent=False)

    async def input_select_down(self) -> None:
        await self._send("2,03", idempotent=False)

    async def set_input_mode(self, *, digital: bool) -> None:
        data = await self._send(f"2,04,{'01' if digital else '00'}")
        self._state.input_mode_digital = (data or "").strip().endswith("1")
        self._notify(self._state)

    async def set_video_source_type(self, kind: VideoSourceType) -> None:
        data = await self._send(f"2,05,{VIDEO_SOURCE_TYPE_TO_CODE[kind]:02d}")
        self._state.video_source_type = code_lookup(VIDEO_SOURCE_TYPE_CODE, data)
        self._notify(self._state)

    # -- Group 4: remaining Audio Processing commands ------------------------

    async def set_stereo_plus_sw(self, *, enabled: bool) -> None:
        data = await self._send(f"4,01,{'01' if enabled else '00'}")
        self._state.stereo_plus_sw = (data or "").strip().endswith("1")
        self._notify(self._state)

    async def cycle_surround_mode(self) -> None:
        data = await self._send("4,02", idempotent=False)
        self._state.surround_mode = clean_mode(data)
        self._notify(self._state)

    async def cycle_dd_dts_mode(self) -> None:
        data = await self._send("4,03", idempotent=False)
        self._state.dd_dts_mode = clean_mode(data)
        self._notify(self._state)

    # -- Group 3: Tuner commands ---------------------------------------------

    async def set_tuner_mono(self, *, mono: bool) -> None:
        data = await self._send(f"3,01,{'01' if mono else '00'}")
        self._state.tuner_mono = (data or "").strip().endswith("1")
        self._notify(self._state)

    async def tuner_frequency_up(self) -> None:
        await self._send("3,02", idempotent=False)

    async def tuner_frequency_down(self) -> None:
        await self._send("3,03", idempotent=False)

    async def tuner_up(self) -> None:
        """Behavior depends on the current `tuner_mode` (frequency step,
        search, or preset step)."""
        await self._send("3,04", idempotent=False)

    async def tuner_down(self) -> None:
        await self._send("3,05", idempotent=False)

    async def set_tuner_mode(self, mode: TunerMode) -> None:
        data = await self._send(f"3,06,{TUNER_MODE_TO_CODE[mode]:02d}")
        self._state.tuner_mode = code_lookup(TUNER_MODE_CODE, data)
        self._notify(self._state)

    async def tuner_search_stop(self) -> str | None:
        """Reply carries the frequency the search stopped on."""
        data = await self._send("3,07")
        frequency = format_frequency(data, self._state.tuner_band) if data else None
        self._state.tuner_frequency = frequency
        self._notify(self._state)
        return frequency

    async def tuner_auto_search(self) -> None:
        await self._send("3,08", idempotent=False)

    async def set_tuner_band(self, band: TunerBand) -> None:
        data = await self._send(f"3,09,{TUNER_BAND_TO_CODE[band]:02d}")
        self._state.tuner_band = code_lookup(TUNER_BAND_CODE, data)
        self._notify(self._state)

    async def set_tuner_pty_select(self, pty: ProgramType) -> None:
        """Verified against real hardware: the reply isn't an echo of `pty`
        -- it's a search *status* (1-15 = a matching station was already
        found, 16 = still searching, 17 = search failed), since selecting a
        PTY starts an asynchronous band search. So this tracks `pty` itself
        optimistically rather than trying to parse that status as a
        ProgramType."""
        await self._send(f"3,10,{PROGRAM_TYPE_TO_CODE[pty]:02d}")
        self._state.tuner_pty_select = pty
        self._notify(self._state)

    async def store_tuner_preset(self, preset: int) -> None:
        """Store the current frequency into preset slot `preset` (1-15)."""
        await self._send(f"3,11,{preset:02d}")

    async def select_tuner_preset(self, preset: int) -> None:
        """Tune to preset slot `preset` (1-15). Named "Get Preset" in the
        protocol doc, but it's an action ("tune to"), not a query. Tracked
        optimistically -- there's no "current preset" query to confirm it."""
        await self._send(f"3,12,{preset:02d}")
        self._state.tuner_preset = preset
        self._notify(self._state)

    async def set_tuner_display_mode(self, mode: TunerDisplayMode) -> None:
        data = await self._send(f"3,13,{TUNER_DISPLAY_MODE_TO_CODE[mode]:02d}")
        self._state.tuner_display_mode = code_lookup(TUNER_DISPLAY_MODE_CODE, data)
        self._notify(self._state)

    async def get_tuner_frequency(self) -> str | None:
        data = await self._send("3,14")
        frequency = format_frequency(data, self._state.tuner_band) if data else None
        self._state.tuner_frequency = frequency
        self._notify(self._state)
        return frequency

    async def get_tuner_station_name(self) -> str | None:
        raw = await self._send("3,15")
        data = (raw or "").strip()
        name = None if not data or set(data) == {"*"} else data
        self._state.tuner_station_name = name
        self._notify(self._state)
        return name

    async def get_tuner_pty(self) -> ProgramType | None:
        data = await self._send("3,16")
        pty = code_lookup(PROGRAM_TYPE_CODE, data)  # 0 -> None (no PTY)
        self._state.tuner_pty_current = pty
        self._notify(self._state)
        return pty

    async def tuner_stop_pty_select(self) -> None:
        await self._send("3,17")

    async def refresh_tuner_info(self) -> None:
        """Best-effort refresh of the three read-only tuner queries (there's
        no push for them, so something has to actively re-query after a
        band/frequency/preset change). Each query is independent -- one
        failing (e.g. a query sent mid-search) must not stop the others."""
        for query in (self.get_tuner_frequency, self.get_tuner_station_name, self.get_tuner_pty):
            try:
                await query()
            except Exception:  # noqa: BLE001
                _LOGGER.debug("Tuner info refresh: %s failed", query.__name__, exc_info=True)
