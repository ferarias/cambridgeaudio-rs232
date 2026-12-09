# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Async Python library (`cambridgeaudio_rs232`) that controls a Cambridge Audio Azur 640R AV receiver over its RS-232 serial-control protocol, verified against protocol doc "Azur 640R Serial Control Protocol V1.13". Built on `serialx`, so the `port` passed to `AzurReceiver` can be a local serial device or any `serialx`-supported URL, including an ESPHome serial-proxy URL. This library has no dependency on Home Assistant; it backs the `cambridgeaudio_rs232` integration in `home-assistant/core` (a sibling checkout at `../ha-cambridgeaudio-rs232` in this environment).

## Commands

Dependency/test management is via `uv`.

- Run all tests: `uv run pytest`
- Run a single test file: `uv run pytest tests/test_receiver.py`
- Run a single test: `uv run pytest tests/test_receiver.py::test_name`
- Run the CLI against a real or virtual port: `python -m cambridgeaudio_rs232 <port> <group,number[,data]>` (see `src/cambridgeaudio_rs232/__main__.py` docstring for more examples, including `-i` interactive mode and `--method`)

CI (`.github/workflows/test.yml`) runs `uv run --python <3.12|3.13|3.14> pytest` on every push/PR. There is no configured linter or type checker in this repo.

## Architecture

- `const.py` — all protocol constants: command/reply group numbers, the `REPLY_RE` regex for parsing a reply line, `FIXED_DATA_PATTERNS` (expected reply-data shape per `"group,number"`, used to detect a malformed/stale reply), and the enums + lookup tables for sources, tuner bands/modes, program types, etc. Helper functions here (`strip_ws`, `code_lookup`, `clean_mode`, `format_frequency`) encode specific, verified-against-real-hardware protocol quirks — read their docstrings before changing them, they are not arbitrary.
- `state.py` — `AzurState`, a plain dataclass holding the last known receiver state. Every field starts `None` and is only ever set from a validated reply; the protocol is strictly command/reply with no unsolicited push from the device, so nothing is guessed.
- `receiver.py` — `AzurReceiver`, the public client:
  - `connect`/`disconnect` manage the `serialx` stream; `subscribe`/`_notify` give callback-based state-change notification (`None` means disconnected).
  - `async_send_command` is the single choke point for wire I/O: it serializes access with a lock, drains stale bytes before writing, validates the reply against `REPLY_RE` + the expected reply group + `FIXED_DATA_PATTERNS`, and retries on timeout/malformed/mismatched replies.
  - The `idempotent` flag on a command controls retry safety: idempotent commands (power, mute, source select, queries) retry blindly on any ambiguous failure; non-idempotent commands (volume/bass/treble/OSD step commands, tuner up/down, mode cycling) only continue retrying on an explicit group-11 device rejection — an ambiguous timeout/malformed reply aborts immediately instead of risking a double real button-press on the hardware.
  - Higher-level methods (`power_on`, `select_source`, `set_bass`, etc.) wrap `async_send_command`/`_send`, update `AzurState`, and call `_notify`. `set_bass`/`set_treble` emulate an absolute set over a protocol that only exposes relative step up/down, by walking toward the target one step at a time.
  - Never log or raise the raw `port` string unredacted — it may embed a transport secret (e.g. an ESPHome API encryption key) in a query string. Always strip at `?` first (see `connect`'s and `async_send_command`'s error paths).
- `__main__.py` — a CLI (`cambridgeaudio-rs232` console script / `python -m cambridgeaudio_rs232`) for exercising an `AzurReceiver` without Home Assistant: raw `group,number[,data]` commands, `--method` to call a named method directly, or `-i` for an interactive REPL.

## Protocol quirks worth knowing before touching `const.py`/`receiver.py`

These are all verified against real hardware, not guesses — see `README.md`'s "Known protocol limitations" and the inline docstrings for the full list:
- No unsolicited state push — state can go stale after a reply-less command (`input_select_up/down`, `tuner_up/down`).
- Bass/treble steps are 2dB, not 1dB as the protocol doc's wording implies.
- The "Get current DD/DTS mode" reply (4,05) replies with reply-number 03, not 05 — `_validate_reply` deliberately does not check reply-number against command-number for this reason.
- Group 2's command-code and reply-code tables for input sources are *not* derivable from each other (Tuner shifts position between the two) — kept as two separate dicts.
- Numeric replies can have a padding space *inside* the value (e.g. `-2` sent as `"- 2"`) — handled by `strip_ws`.

## Testing approach

Tests never touch real hardware: `tests/conftest.py` monkeypatches `serialx.open_serial_connection` with an in-memory `FakeWriter`/`StreamReader` pair driven by a scripted `respond(bytes) -> bytes | None` function (see the `canned()` helper for the common case of a fixed `{sent: reply}` mapping). Use `make_receiver` fixture to get a connected `(receiver, writer, reader)` tuple in a test.
