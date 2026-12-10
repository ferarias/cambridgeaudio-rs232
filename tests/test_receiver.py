from __future__ import annotations

import pytest

from cambridgeaudio_rs232 import AzurReceiver, InputSource
from cambridgeaudio_rs232.receiver import AzurConnectionError, AzurDeviceError, AzurProtocolError

from .conftest import canned


async def test_connect_sets_connected(make_receiver) -> None:
    receiver, _writer, _reader = await make_receiver(canned({}))
    assert receiver.connected is True


async def test_disconnect_clears_connected_and_notifies(make_receiver) -> None:
    receiver, _writer, _reader = await make_receiver(canned({}))
    seen: list[object] = []
    receiver.subscribe(seen.append)

    await receiver.disconnect()

    assert receiver.connected is False
    assert seen == [None]


async def test_power_on_updates_state(make_receiver) -> None:
    receiver, _writer, _reader = await make_receiver(canned({"1,01,1": "06,01,1"}))

    await receiver.power_on()

    assert receiver.state.power is True


async def test_power_standby_updates_state(make_receiver) -> None:
    receiver, _writer, _reader = await make_receiver(canned({"1,01,0": "06,01,0"}))

    await receiver.power_standby()

    assert receiver.state.power is False


async def test_volume_up_parses_resulting_db(make_receiver) -> None:
    receiver, _writer, _reader = await make_receiver(canned({"1,02": "06,02,-20"}))

    await receiver.volume_up()

    assert receiver.state.volume_db == -20


async def test_select_source_uses_reply_code_table(make_receiver) -> None:
    # Tuner is command-code 00 but reply-code 9 -- this exercises that the
    # reply table (not the command table) is what populates state.
    receiver, _writer, _reader = await make_receiver(canned({"2,01,00": "07,01,09"}))

    await receiver.select_source(InputSource.TUNER)

    assert receiver.state.source is InputSource.TUNER


async def test_device_rejection_raises_device_error(make_receiver) -> None:
    receiver, _writer, _reader = await make_receiver(canned({"1,01,1": "11,01"}))

    with pytest.raises(AzurDeviceError):
        await receiver.power_on()


async def test_malformed_reply_raises_protocol_error(make_receiver) -> None:
    def respond(data: bytes) -> bytes:
        return b"garbage\r"

    receiver, _writer, _reader = await make_receiver(respond)

    with pytest.raises(AzurProtocolError):
        await receiver.async_send_command("1,01,1", idempotent=False, timeout=0.2)


async def test_non_idempotent_command_does_not_retry_on_timeout(make_receiver) -> None:
    receiver, writer, _reader = await make_receiver(canned({}))  # never replies

    with pytest.raises(TimeoutError):
        await receiver.async_send_command("1,02", idempotent=False, timeout=0.05)

    assert len(writer.sent) == 1  # no retry attempted


async def test_idempotent_command_retries_then_succeeds(make_receiver) -> None:
    attempts = {"n": 0}

    def respond(data: bytes) -> bytes | None:
        attempts["n"] += 1
        if attempts["n"] < 3:
            return None  # simulate a dropped/garbled reply -> timeout
        return b"#06,01,1\r"

    receiver, writer, _reader = await make_receiver(respond)

    reply = await receiver.async_send_command("1,01,1", idempotent=True, timeout=0.05)

    assert reply == "#06,01,1"
    assert len(writer.sent) == 3


async def test_not_connected_raises(make_receiver) -> None:
    receiver, _writer, _reader = await make_receiver(canned({}))
    await receiver.disconnect()

    with pytest.raises(AzurConnectionError):
        await receiver.async_send_command("1,01,1")


async def test_set_bass_walks_to_target(make_receiver) -> None:
    # Each step is 2dB; bass_up/bass_down just echo the resulting value.
    current = {"db": 0}

    def respond(data: bytes) -> bytes:
        sent = data.decode("ascii").strip().lstrip("#")
        if sent == "1,04":
            current["db"] += 2
        elif sent == "1,05":
            current["db"] -= 2
        return f"#06,04,{current['db']:+d}\r".encode("ascii")

    receiver, _writer, _reader = await make_receiver(respond)

    await receiver.set_bass(6)

    assert receiver.state.bass_db == 6


async def test_set_bass_rounds_to_nearest_even_step(make_receiver) -> None:
    current = {"db": 0}

    def respond(data: bytes) -> bytes:
        sent = data.decode("ascii").strip().lstrip("#")
        if sent == "1,04":
            current["db"] += 2
        elif sent == "1,05":
            current["db"] -= 2
        return f"#06,04,{current['db']:+d}\r".encode("ascii")

    receiver, _writer, _reader = await make_receiver(respond)

    await receiver.set_bass(5)  # not reachable -> rounds down to 4

    assert receiver.state.bass_db == 4


async def test_set_bass_stops_when_clamped(make_receiver) -> None:
    # Hardware clamps at -8dB even though -6 is requested: every down-step
    # past -8 echoes -8 again (no movement), so the walk must stop early
    # instead of looping toward an unreachable target.
    current = {"db": 0}

    def respond(data: bytes) -> bytes:
        sent = data.decode("ascii").strip().lstrip("#")
        if sent == "1,05" and current["db"] > -8:
            current["db"] -= 2
        return f"#06,04,{current['db']:+d}\r".encode("ascii")

    receiver, _writer, _reader = await make_receiver(respond)

    await receiver.set_bass(-10)

    assert receiver.state.bass_db == -8


async def test_set_volume_walks_to_target(make_receiver) -> None:
    # Each step is 1dB; volume_up/volume_down just echo the resulting value.
    current = {"db": -50}

    def respond(data: bytes) -> bytes:
        sent = data.decode("ascii").strip().lstrip("#")
        if sent == "1,02":
            current["db"] += 1
        elif sent == "1,03":
            current["db"] -= 1
        return f"#06,02,{current['db']:+d}\r".encode("ascii")

    receiver, _writer, _reader = await make_receiver(respond)

    await receiver.set_volume(-44)

    assert receiver.state.volume_db == -44


async def test_set_volume_clamps_to_range(make_receiver) -> None:
    current = {"db": -50}

    def respond(data: bytes) -> bytes:
        sent = data.decode("ascii").strip().lstrip("#")
        if sent == "1,02":
            current["db"] += 1
        elif sent == "1,03":
            current["db"] -= 1
        return f"#06,02,{current['db']:+d}\r".encode("ascii")

    receiver, _writer, _reader = await make_receiver(respond)

    await receiver.set_volume(10)  # above MAX (-4) -> clamps to -4

    assert receiver.state.volume_db == -4


async def test_set_volume_stops_when_clamped(make_receiver) -> None:
    # Hardware clamps at -90dB (MIN) even though -95 is requested: every
    # down-step past -90 echoes -90 again (no movement), so the walk must
    # stop early instead of looping toward an unreachable target.
    current = {"db": -88}

    def respond(data: bytes) -> bytes:
        sent = data.decode("ascii").strip().lstrip("#")
        if sent == "1,03" and current["db"] > -90:
            current["db"] -= 1
        return f"#06,02,{current['db']:+d}\r".encode("ascii")

    receiver, _writer, _reader = await make_receiver(respond)

    await receiver.set_volume(-95)  # clamped to -90 by set_volume itself

    assert receiver.state.volume_db == -90
