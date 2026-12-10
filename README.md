# cambridgeaudio-rs232

Async Python library to control a Cambridge Audio Azur 640R AV receiver over its RS-232 serial-control protocol (verified against protocol doc "Azur 640R Serial Control Protocol V1.13").

Built on [`serialx`](https://pypi.org/project/serialx/), so a `port` can be a local serial device (`/dev/ttyUSB0`, `COM3`), or any URL scheme `serialx` supports — including an ESPHome serial-proxy URL (e.g. a Home Assistant Connect AUX-2 exposing the receiver's RS-232 port over ESPHome's native API).

This library intentionally has no dependency on Home Assistant. It backs the `cambridgeaudio_rs232` integration in [home-assistant/core](https://github.com/home-assistant/core).

## Install

```bash
pip install cambridgeaudio-rs232
```

## Usage

```python
import asyncio
from cambridgeaudio_rs232 import AzurReceiver

async def main() -> None:
    receiver = AzurReceiver("/dev/ttyUSB0")
    await receiver.connect()
    await receiver.power_on()
    await receiver.select_source(receiver.state.source)
    await receiver.disconnect()

asyncio.run(main())
```

See [`docs/USER_MANUAL.md`](docs/USER_MANUAL.md) for a full implementer's guide: state model, subscriptions, idempotency/retry semantics, the complete method reference, and protocol gotchas.

## CLI

```bash
python -m cambridgeaudio_rs232 /dev/ttyUSB0 1,01,1   # raw "group,number[,data]" command
python -m cambridgeaudio_rs232 /dev/ttyUSB0 -i       # interactive mode
python -m cambridgeaudio_rs232 /dev/ttyUSB0 --method set_bass --arg -4
```

## Known protocol limitations

- Strictly command/reply — no unsolicited state push from the receiver (e.g. front-panel/remote changes aren't reflected).
- Volume/bass/treble only have relative up/down commands; absolute `set_bass`/`set_treble` are emulated by stepping toward a target and reading back each step's reply.
- `input_select_up`/`input_select_down` and `tuner_up`/`tuner_down` replies carry no data, so source/tuner state can go stale after using them.

## License

MIT
