"""Shared fixtures: a fake serial transport so tests never need real
hardware. `serialx.open_serial_connection` is monkeypatched to hand back an
in-memory `asyncio.StreamReader` and a `FakeWriter` that can be scripted to
feed back canned replies for whatever bytes it sees written to it."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import pytest

import cambridgeaudio_rs232.receiver as receiver_module
from cambridgeaudio_rs232 import AzurReceiver

Responder = Callable[[bytes], bytes | None]


class FakeWriter:
    """Minimal stand-in for `asyncio.StreamWriter`."""

    def __init__(self, reader: asyncio.StreamReader, respond: Responder) -> None:
        self._reader = reader
        self._respond = respond
        self.sent: list[bytes] = []
        self.closed = False

    def write(self, data: bytes) -> None:
        self.sent.append(data)
        reply = self._respond(data)
        if reply is not None:
            self._reader.feed_data(reply)

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        return None


@pytest.fixture
def make_receiver(monkeypatch: pytest.MonkeyPatch):
    """Factory fixture: `await make_receiver(respond)` connects an
    `AzurReceiver` wired to a fake transport driven by `respond`, and
    returns `(receiver, writer, reader)`."""

    state: dict[str, Responder] = {}

    async def fake_open_serial_connection(*, url: str, **kwargs: object):
        reader = asyncio.StreamReader()
        writer = FakeWriter(reader, state["respond"])
        state["reader"] = reader
        state["writer"] = writer
        return reader, writer

    monkeypatch.setattr(receiver_module.serialx, "open_serial_connection", fake_open_serial_connection)

    async def _factory(respond: Responder) -> tuple[AzurReceiver, FakeWriter, asyncio.StreamReader]:
        state["respond"] = respond
        receiver = AzurReceiver("fake://port")
        await receiver.connect()
        return receiver, state["writer"], state["reader"]

    return _factory


def canned(replies: dict[str, str]) -> Responder:
    """Build a `respond` function from a {sent "group,number[,data]": reply
    body} mapping. The sent command is matched after stripping the leading
    '#' and trailing CR; the reply is sent back as "#<reply>\\r"."""

    def _respond(data: bytes) -> bytes | None:
        sent = data.decode("ascii").strip().lstrip("#")
        reply = replies.get(sent)
        if reply is None:
            return None
        return f"#{reply}\r".encode("ascii")

    return _respond
