# `cambridgeaudio_rs232` — User's Manual

This is an implementer's guide to the library: how to connect, how state and
notifications work, the full method surface, error handling, retry
semantics, and the gotchas that matter when you build something on top of it
(a Home Assistant integration, a CLI tool, a test harness, etc).

It assumes you've read the one-paragraph pitch in `README.md`. This document
goes deeper on *how to use it correctly*.

## Contents

- [Installing](#installing)
- [Connecting](#connecting)
- [The state model](#the-state-model)
- [Subscribing to state changes](#subscribing-to-state-changes)
- [Sending commands: two ways](#sending-commands-two-ways)
- [Error types and what to do with them](#error-types-and-what-to-do-with-them)
- [Idempotency and retries — read this before calling anything](#idempotency-and-retries--read-this-before-calling-anything)
- [Method reference](#method-reference)
- [Absolute "set" helpers (`set_volume`/`set_bass`/`set_treble`)](#absolute-set-helpers-set_volumeset_bassset_treble)
- [Things this library cannot do for you](#things-this-library-cannot-do-for-you)
- [The CLI](#the-cli)
- [Testing against this library](#testing-against-this-library)

---

## Installing

```bash
pip install cambridgeaudio-rs232
```

Requires Python 3.12+. The only runtime dependency is
[`serialx`](https://pypi.org/project/serialx/).

## Connecting

```python
import asyncio
from cambridgeaudio_rs232 import AzurReceiver

async def main() -> None:
    receiver = AzurReceiver("/dev/ttyUSB0")
    await receiver.connect()
    try:
        await receiver.power_on()
    finally:
        await receiver.disconnect()

asyncio.run(main())
```

`port` is passed straight through to `serialx.open_serial_connection`, so it
can be:

- a local serial device: `/dev/ttyUSB0`, `COM3`
- any URL scheme `serialx` supports, including an ESPHome serial-proxy URL
  (e.g. a Home Assistant Connect AUX-2 exposing the receiver's RS-232 port
  over ESPHome's native API)

**Never log or display the raw `port` string.** An ESPHome URL can embed an
API encryption key in its query string. If you need to show the port in a
UI or error message, strip at the first `?`:

```python
safe_port = port.split("?", 1)[0]
```

`connect()` raises `AzurConnectionError` on failure — the library already
does this stripping internally for its own error messages, but if you catch
the underlying exception yourself (you generally shouldn't need to), apply
the same rule.

`connect()`/`disconnect()` are not reentrant-safe to call concurrently with
each other or with commands — call them from a single place that owns the
receiver's lifecycle (e.g. your integration's setup/unload hooks).

## The state model

`receiver.state` is an `AzurState` — a plain dataclass, one field per piece
of receiver state the library knows how to track. **Every field starts as
`None` and is only ever set from a validated reply.** The protocol is
strictly command/reply with no unsolicited push from the device, so nothing
is ever guessed or assumed:

- Right after `connect()`, before you've sent anything, `receiver.state` is
  all-`None`. There is no "get everything" query in this protocol, so you
  cannot resync on connect — the device simply doesn't expose that.
- A field only becomes non-`None` once you've called the method that
  queries or changes it. E.g. `state.volume_db` stays `None` until you call
  `volume_up()`/`volume_down()`/`set_volume()` at least once, because the
  only way the device reports volume is as the *result* of a step command.
- If you build a UI on top of this, treat the entity as having an
  "assumed state" (in Home Assistant terms, `assumed_state = True`) rather
  than a reliably-known one, at least until your own commands have
  populated it.

Two state fields are explicitly tracked **optimistically** rather than from
a device echo, because the protocol doesn't give you a way to confirm them:

- `tuner_preset` (set by `select_tuner_preset` — "Get Preset" is actually an
  action with no distinct "current preset" readback)
- `tuner_pty_select` (set by `set_tuner_pty_select` — the device's reply is
  a search *status*, not an echo of the PTY you asked for; see
  [Method reference](#method-reference))

## Subscribing to state changes

```python
def on_update(state: AzurState | None) -> None:
    if state is None:
        print("disconnected")
    else:
        print("volume:", state.volume_db)

unsubscribe = receiver.subscribe(on_update)
...
unsubscribe()
```

- Every higher-level method (`power_on`, `select_source`, `set_bass`, ...)
  updates `receiver.state` in place and then calls every subscribed
  callback with that same `AzurState` object.
- A callback is called with `None` exactly once, when the connection is
  lost (either you called `disconnect()`, or a transport-level error was
  detected on a command). Treat `None` as "mark the whole device
  unavailable", not as "one field changed."
- An exception raised inside your callback is caught and logged
  (`_LOGGER.exception`) — it will not break other listeners or abort the
  command that triggered the notification. Don't rely on exceptions from a
  listener propagating anywhere.
- There's no polling/refresh timer built into the library. If you need
  periodically-refreshed read-only state (tuner frequency/station/PTY,
  surround/DD-DTS mode), you have to call the relevant `get_*`/`refresh_*`
  method yourself on your own schedule.

## Sending commands: two ways

**Prefer the high-level methods** (`power_on`, `select_source`, `set_bass`,
...) over raw commands. They:

- build the correct `"group,number[,data]"` string and know the right
  reply-data shape to validate against
- pick the correct `idempotent` flag for you (see next section)
- update `receiver.state` and notify subscribers
- hide protocol quirks (code remapping, sign-padding, the 4,05→03 reply
  quirk, etc — see [Method reference](#method-reference))

Only drop to the raw layer if you genuinely need a command this library
doesn't wrap yet:

```python
reply = await receiver.async_send_command("1,02", idempotent=False)
```

`async_send_command` returns the full validated reply string (e.g.
`"6,02,-16"` for a volume-up reply) with the leading `#` and trailing `CR`
already stripped. If you just want the reply's *data* field, there's a
private `_send` helper the built-in methods use internally — it's not part
of the public API, so for raw commands parse `reply` yourself if you need
the data:

```python
import re
from cambridgeaudio_rs232 import REPLY_RE  # not exported — see note below
```

(`REPLY_RE` is currently an internal constant in `const.py`, not part of
the package's public `__init__` exports — if you need the data field from a
raw reply, split on `,` yourself rather than importing it.)

**You must set `idempotent=False` yourself for any raw relative
step/cycle command** (volume/bass/treble up-down, input/tuner up-down, mode
cycling, OSD navigation). The default is `idempotent=True`, which retries
blindly on an ambiguous timeout/malformed reply — for a step/cycle command,
a blind retry is a real second button-press on the hardware, not a harmless
resend. See the next section for why this matters.

## Error types and what to do with them

All exceptions derive from `AzurError`:

| Exception | When it's raised | What it means |
| --- | --- | --- |
| `AzurConnectionError` | `connect()` fails; a command detects the connection was lost (`ConnectionResetError`, `BrokenPipeError`, incomplete read); you call a command while not connected | The transport is gone. Mark the device unavailable (you'll also get a `None` state-callback for the latter two cases) and re-`connect()` before trying again. |
| `AzurProtocolError` | A reply timed out, didn't match `#<group>,<number>[,<data>]`, came back with the wrong reply group, or had data that didn't match the expected shape for that command | The device didn't answer the way this command expects. The connection itself is still considered up. |
| `AzurDeviceError` (subclass of `AzurProtocolError`) | The device replied with a group-11 error (`#11,01` unknown group, `#11,02` unknown command number, `#11,03` bad command data) | The device actively rejected the command — a different situation from an ambiguous timeout, and the one case where even a non-idempotent command keeps retrying (see below). |

Catch `AzurConnectionError` separately from `AzurProtocolError` if your
caller needs to distinguish "the link is down" from "that one command
didn't go through" — a protocol error on one command does not imply the
connection needs to be re-established.

## Idempotency and retries — read this before calling anything

Every command method and `async_send_command` takes `idempotent: bool`
(default `True` on the raw call; the built-in methods already choose the
right value for you). This single flag controls retry behavior, and
getting it backwards on a raw command can cause real double-presses on the
hardware:

- **Idempotent** commands (power, mute, source select, all `get_*`
  queries) are safe to retry blindly on *any* ambiguous failure — a
  timeout, a malformed reply, a reply from the wrong group. Setting an
  absolute value or re-reading a query twice has no unwanted side effect.
  These retry up to `IDEMPOTENT_RETRIES` (8) times.
- **Non-idempotent** commands (volume/bass/treble step, input/tuner
  up-down, mode cycling, OSD navigation) only continue retrying when the
  device *explicitly* rejected the command with a group-11 error
  (`AzurDeviceError`) — that's unambiguous, so it's safe to resend. Any
  other failure (timeout, malformed/mismatched reply) aborts immediately
  after the first attempt (bounded to 3 total attempts, but a non-rejection
  failure breaks out before using them all) rather than risking a second
  real step on the hardware if the first one actually landed.

If you're calling the high-level methods, you don't need to think about
this — `volume_up()`, `bass_up()`, `tuner_up()`, `cycle_surround_mode()`,
the OSD navigation methods, etc. already pass `idempotent=False`
internally. You only need to set it yourself when calling
`async_send_command` with a raw command string.

All command I/O is serialized through an internal lock, and each attempt
drains any stale leftover bytes before writing — you don't need your own
queueing on top of this, but you do need to await each call rather than
firing several concurrently expecting them to interleave usefully; they'll
simply queue on the lock.

## Method reference

Methods are grouped by protocol command group. Every method whose reply
carries data updates the relevant `AzurState` field and notifies
subscribers before returning (exceptions noted below).

### Amplifier (group 1)

| Method | Notes |
| --- | --- |
| `power_on()` / `power_standby()` | Absolute set. Updates `state.power`. |
| `volume_up()` / `volume_down()` | Non-idempotent. Updates `state.volume_db` (`-90`..`0`, where `-90` = mute, `0` = max). |
| `set_volume(target_db)` | Emulated absolute set — see [below](#absolute-set-helpers-set_volumeset_bassset_treble). |
| `bass_up()` / `bass_down()` | Non-idempotent. Updates `state.bass_db`. **Real step size is 2 dB**, not 1 dB as the protocol doc's "-10 to 10" wording implies — 11 real positions: -10, -8, …, 8, 10. |
| `set_bass(target_db)` | Emulated absolute set, rounds to the nearest even value — see below. |
| `treble_up()` / `treble_down()` | Same 2 dB-step caveat as bass. Updates `state.treble_db`. |
| `set_treble(target_db)` | Same emulation as `set_bass`. |
| `sub_on()` / `sub_off()` | Reply carries no data — `state.sub_on` is an assumed-state write, not a device echo. |
| `set_lfe_trim(trim_db)` | `trim_db` is `-10..0` (your natural units); the wire protocol encodes it as a `0..10` unsigned magnitude — the method does that conversion for you. |
| `set_dynamic_range(level)` | `level` is `0..4` (quarters: `0` = off/full range, `4` = full compression). Clamped to range. |
| `mute_on()` / `mute_off()` | Absolute set. Updates `state.muted`. |
| `osd_on()` / `osd_off()` | Idempotent (no state tracked). |
| `osd_up()` / `osd_down()` / `osd_left()` / `osd_right()` / `osd_enter()` | Non-idempotent navigation; no state tracked. |

### Source (group 2)

| Method | Notes |
| --- | --- |
| `select_source(source: InputSource)` | Absolute set. **Important:** the command code you send and the reply code you get back use *different* numbering for Tuner (command code `00`, reply code `9`) — this is handled internally via two separate lookup tables (`SOURCE_COMMAND_CODE`/`SOURCE_REPLY_CODE`); you never need to think about it, just pass an `InputSource` member. `InputSource` deliberately has no member for command code `09` (reserved/`####` on the wire) — never try to select it. |
| `input_select_up()` / `input_select_down()` | Non-idempotent. **Reply carries no data** — `state.source` is left stale after calling these; if you need the new source, follow up with your own read of the device's front panel reply via `select_source`'s own echo path, or simply track it yourself optimistically in your own layer. |
| `set_input_mode(digital: bool)` | Absolute set. Updates `state.input_mode_digital`. |
| `set_video_source_type(kind: VideoSourceType)` | Absolute set. Updates `state.video_source_type`. |

### Tuner (group 3)

| Method | Notes |
| --- | --- |
| `set_tuner_mono(mono: bool)` | Absolute set. Updates `state.tuner_mono`. |
| `tuner_frequency_up()` / `tuner_frequency_down()` | Non-idempotent; no state tracked directly (follow with `get_tuner_frequency()` if you need the new value). |
| `tuner_up()` / `tuner_down()` | Non-idempotent. **Behavior depends on the current `tuner_mode`** (frequency step, search, or preset step) — same command number, different device behavior depending on prior `set_tuner_mode` call. |
| `set_tuner_mode(mode: TunerMode)` | Absolute set — controls what `tuner_up`/`tuner_down` actually do. Updates `state.tuner_mode`. |
| `tuner_search_stop()` | Returns the frequency the search stopped on (also updates `state.tuner_frequency`). Needs `state.tuner_band` to already be known to format correctly — see `format_frequency` caveat below. |
| `tuner_auto_search()` | Non-idempotent. |
| `set_tuner_band(band: TunerBand)` | Absolute set. Updates `state.tuner_band`. **Set this before relying on frequency formatting** — FM and AM encode frequency differently on the wire (below). |
| `set_tuner_pty_select(pty: ProgramType)` | **The device's reply is not an echo of the PTY you requested** — it's a search status (`1`-`15` = a station matching *some* PTY was found, `16` = still searching, `17` = search failed). The method tracks `state.tuner_pty_select` optimistically as the value you asked for, rather than trying to parse the status as a `ProgramType`. Don't assume the search actually landed on that PTY — if you need to know, follow up with `get_tuner_pty()`. |
| `store_tuner_preset(preset)` | `preset` is `1..15`. No state tracked (nothing to track — it's a write, not a readable setting). |
| `select_tuner_preset(preset)` | Despite being named "Get Preset" in the protocol doc, **this is an action** ("tune to preset N"), not a query. Updates `state.tuner_preset` optimistically — there is no "what preset is currently tuned" query to confirm it. |
| `set_tuner_display_mode(mode: TunerDisplayMode)` | Absolute set. Updates `state.tuner_display_mode`. |
| `get_tuner_frequency()` | Query. Returns a formatted string, also updates `state.tuner_frequency`. |
| `get_tuner_station_name()` | Query. A device reply of all `*` characters (no RDS station name available) is normalized to `None`, not returned as `"********"`. |
| `get_tuner_pty()` | Query. Code `0` ("No PTY") is normalized to `None`, not `ProgramType` of some kind. |
| `tuner_stop_pty_select()` | Idempotent, no state tracked. |
| `refresh_tuner_info()` | Convenience: calls `get_tuner_frequency`, `get_tuner_station_name`, `get_tuner_pty` in sequence. **Each query failing independently does not abort the others** (useful right after a band/preset change, when the device may be mid-search for one of them) — exceptions are swallowed and logged at debug level, not raised to you. If you need to know whether any of them failed, call them individually instead. |

**Frequency encoding** (`get_tuner_frequency`, `tuner_search_stop`): the
device always sends 5 digits. FM has an implied 2-digit decimal
(`"09525"` → `"95.25"` MHz); AM is a plain whole-number kHz value
(`"00522"` → `"522"` kHz). The formatting methods take `state.tuner_band`
as a parameter internally — if you haven't called `set_tuner_band()` (or
otherwise don't know the current band) before calling these, the formatter
falls back to the FM-style format, which will be wrong for AM. Set the band
explicitly if you care about this and can't be sure it's already FM.

### Audio processing (group 4)

| Method | Notes |
| --- | --- |
| `set_stereo_plus_sw(enabled: bool)` | Absolute set. Updates `state.stereo_plus_sw`. |
| `cycle_surround_mode()` | Non-idempotent — **there is no absolute "select mode X" command in the protocol**, only cycle-to-next. Updates `state.surround_mode` with the free-text string the device reports (e.g. `"PCM + PLIIx Movie"`), or `None` if the device replies `"MODE UNAVAILABLE"`. |
| `cycle_dd_dts_mode()` | Same cycle-only caveat. Updates `state.dd_dts_mode`. |
| `get_surround_mode()` | Query (group 4, command `04`). Same normalization as above. |
| `get_dd_dts_mode()` | Query (group 4, command `05`). **The device replies with reply-number `03`, not `05`**, as if it were answering the *cycle* command — this is a verified real-hardware quirk, not a bug in this library. `_validate_reply` deliberately does not check reply-number against command-number for this exact reason; you don't need to work around it yourself. |

Because the protocol gives you no code table and no fixed/known cycle
length for surround or DD/DTS modes, **there is no way to build an
emulated absolute "set to mode X"** the way `set_volume`/`set_bass` work —
you don't know how many steps away you are, or even a stable ordering,
since the available modes depend on the current source and incoming
signal format. If your application needs "set to a specific mode," you'll
have to cycle and read back `state.surround_mode`/`state.dd_dts_mode`
yourself until you see the string you want, with your own give-up logic —
this library won't do that walk for you.

### Version (group 5)

| Method | Notes |
| --- | --- |
| `get_software_version()` | Query. Updates `state.sw_version`. |
| `get_protocol_version()` | Query. Updates `state.protocol_version`. |

## Absolute "set" helpers (`set_volume`/`set_bass`/`set_treble`)

The protocol only exposes relative step up/down for volume, bass, and
treble — no absolute "set to X" command exists on the wire. These three
methods emulate one by walking toward the target one step at a time,
reading back each step's echoed value:

- `set_volume(target_db)` — clamps to `-90..-4`; up to 88 step attempts.
- `set_bass(target_db)` / `set_treble(target_db)` — clamp to `-10..10`,
  round down to the nearest even value (2 dB step size — see above); up to
  12 step attempts.

Behavior worth knowing if you build on these:

- Each individual step is sent `idempotent=False`, same as calling
  `volume_up()`/`bass_up()`/etc. yourself — this is intentional, since a
  blind retry inside a single step would double-step.
- A single step failing with `AzurProtocolError` does **not** abort the
  whole walk — the loop just re-reads `state` and re-decides direction on
  the next iteration. The last such error is only raised at the end, and
  only if the target was never reached.
- The loop is hard-capped, independent of clamp-detection, specifically so
  an unreachable target can't oscillate forever between the two nearest
  reachable values.
- If `state.volume_db`/`bass_db`/`treble_db` is still `None` (nothing read
  yet), the method picks an initial direction using the midpoint of the
  valid range, since it has no "current value" to compare against.

If you're calling `set_bass`/`set_treble` from the CLI, use `--method`
rather than trying to express the walk as a raw command — see
[`__main__.py`](../src/cambridgeaudio_rs232/__main__.py)'s own docstring.

## Things this library cannot do for you

- **Resync full state on connect.** There is no "get everything" query in
  this protocol — only specific `get_*` queries for groups 3/4/5. Power,
  volume, mute, and source have *no* query command at all in groups 1/2;
  they only become known once you've sent a step/select command yourself.
  Build your application to treat these as unknown until first write, not
  as something you can read back proactively.
- **React to front-panel/remote-control changes.** The protocol is
  strictly command/reply; there's no push notification for changes made
  outside this library's control (someone adjusting volume with the
  physical remote, for instance). `receiver.state` only reflects what
  *this library* has sent and read back.
- **Select an exact surround/DD-DTS mode.** See the group 4 section above
  — cycle-only, no code table, no fixed ordering.
- **Tell you the current tuner preset or whether a PTY search actually
  landed on the requested type**, beyond the optimistic tracking described
  above — there's no query for either.

## The CLI

Useful for exercising the device directly while developing against it, or
for debugging a specific reply without writing a script:

```bash
# raw group,number[,data] command
python -m cambridgeaudio_rs232 /dev/ttyUSB0 1,01,1

# interactive REPL — reads commands from stdin until EOF/quit
python -m cambridgeaudio_rs232 /dev/ttyUSB0 -i

# call a named method directly (needed for set_bass/set_treble/set_volume,
# whose step-walking logic isn't a single raw command)
python -m cambridgeaudio_rs232 /dev/ttyUSB0 --method set_bass --arg -4

# a relative step/cycle raw command — always pass this, see Idempotency section
python -m cambridgeaudio_rs232 /dev/ttyUSB0 1,04 --non-idempotent
```

`--timeout` (default 3s) controls the reply timeout for raw commands and
the interactive REPL.

## Testing against this library

If you're writing tests for code that uses `AzurReceiver` (rather than
testing this library itself), don't try to stand up a real serial port.
This library's own test suite monkeypatches
`serialx.open_serial_connection` with an in-memory fake
writer/reader pair driven by a scripted `respond(bytes) -> bytes | None`
function — see `tests/conftest.py`'s `make_receiver` fixture and `canned()`
helper for the common case of a fixed `{sent: reply}` mapping. The same
pattern works for testing a consumer of this library: patch
`serialx.open_serial_connection` the same way rather than mocking
`AzurReceiver` itself, so your tests exercise the real validation/retry
logic.
