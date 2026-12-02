#!/usr/bin/env python3
"""CLI to exercise an `AzurReceiver` directly, without Home Assistant.

Most commands can be exercised as raw "group,number[,data]" strings. A few
higher-level methods are worth calling directly instead -- in particular
`set_bass`/`set_treble`, whose step-walking-to-a-target loop isn't
expressible as a single raw command.

CAUTION: a raw command defaults to idempotent=True, which retries blindly
on a rejected/malformed reply. For a relative step/cycle command (bass,
treble, volume, input/tuner up-down, mode cycling, OSD navigation) each
retry is a REAL extra press on the hardware, not a harmless re-send.
Pass --non-idempotent for any such command.

Examples:
    python -m cambridgeaudio_rs232 /dev/ttyUSB0 1,01,1
    python -m cambridgeaudio_rs232 /dev/ttyUSB0 -i
    python -m cambridgeaudio_rs232 /dev/ttyUSB0 --method set_bass --arg -4
    python -m cambridgeaudio_rs232 /dev/ttyUSB0 1,04 --non-idempotent
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from . import AzurError, AzurReceiver


async def _run(receiver: AzurReceiver, args: argparse.Namespace) -> int:
    await receiver.connect()
    try:
        if args.interactive:
            return await _interactive(receiver, args)
        if args.method:
            method = getattr(receiver, args.method, None)
            if method is None:
                print(f"no such method: {args.method}", file=sys.stderr)
                return 1
            result = await (method(int(args.arg)) if args.arg is not None else method())
            print(result if result is not None else receiver.state)
            return 0
        reply = await receiver.async_send_command(
            args.command, idempotent=not args.non_idempotent, timeout=args.timeout
        )
        print(reply)
        return 0
    finally:
        await receiver.disconnect()


async def _interactive(receiver: AzurReceiver, args: argparse.Namespace) -> int:
    print("Enter commands as group,number[,data]. 'quit' or EOF to exit.")
    loop = asyncio.get_event_loop()
    while True:
        try:
            line = await loop.run_in_executor(None, input, "> ")
        except EOFError:
            return 0
        line = line.strip()
        if not line or line in ("quit", "exit"):
            return 0
        try:
            reply = await receiver.async_send_command(
                line, idempotent=not args.non_idempotent, timeout=args.timeout
            )
            print(reply)
        except AzurError as exc:
            print(f"error: {exc}", file=sys.stderr)


async def main_async() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("port", help="serial port or serialx URL (e.g. /dev/ttyUSB0, COM3, esphome-hass://...)")
    parser.add_argument("command", nargs="?", help="raw command as group,number[,data] e.g. 1,02")
    parser.add_argument("--method", help="call a named AzurReceiver method directly instead of a raw command (e.g. set_bass, set_treble)")
    parser.add_argument("--arg", help="single integer argument to pass to --method")
    parser.add_argument("-i", "--interactive", action="store_true", help="read commands from stdin until EOF/quit")
    parser.add_argument("--timeout", type=float, default=3.0, help="reply timeout in seconds (default 3)")
    parser.add_argument("--non-idempotent", action="store_true", help="for raw commands: don't retry a rejected/malformed reply (use for any relative step/cycle command -- see caution above)")
    args = parser.parse_args()

    if not args.command and not args.interactive and not args.method:
        parser.error("provide a command, --method, or use -i for interactive mode")

    receiver = AzurReceiver(args.port)
    try:
        return await _run(receiver, args)
    except AzurError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def main() -> int:
    return asyncio.run(main_async())


if __name__ == "__main__":
    sys.exit(main())
