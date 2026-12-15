"""python -m relay <command> --config relay.toml

  check-chat   Step 2 check against your Open WebUI: create a chat, write a
               relay line, get the Master's reply, parse it, report the timing
               and which write mode your server needs.
  demo         The full relay with a MOCK bridge (no devices): watch the
               session chat while you type b1 / b2 / b3 / b4 / civet / quit here.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as _dt
import sys
import threading
import time
from pathlib import Path

from .bridge import MockBridge
from .chat import ChatError, OpenWebUIConductor
from .commands import parse_reply
from .config import load_config
from .runtime import Relay
from .sessionlog import SessionLog

CHECK_LINE = ('[relay] CHECK. This is a connection test, not a session. Reply with exactly this line: '
              'tone:flat | device:none | say "Check."')


async def check_chat(config_path: Path) -> int:
    cfg = load_config(config_path)
    chat = OpenWebUIConductor(cfg, reply_wait_s=60)
    try:
        await chat.start()
        print(f"Chat created: {chat.chat_id}")
        await chat.post("[relay] Connection check.")
        started = time.perf_counter()
        reply = await chat.decide(CHECK_LINE)
    except ChatError as exc:
        print(f"FAILED: {exc}")
        return 1
    if reply is None:
        print("FAILED: no reply within 60 s (is master_model_id right?)")
        return 1
    cmd = parse_reply(reply)
    print(f"Write mode: {chat.mode}")
    print(f"Reply in {time.perf_counter() - started:.1f} s: {reply!r}")
    print(f"Parsed: tone={cmd.tone} device={cmd.device} text={cmd.text!r} unknown={cmd.unknown}")
    ok = cmd.tone == "flat" and cmd.device == "none" and cmd.text == "Check."
    print("OK: the relay can drive this chat." if ok else
          "WARNING: the reply did not follow the grammar exactly; check the Master's instructions.")
    return 0 if ok else 2


async def demo(config_path: Path) -> int:
    cfg = load_config(config_path)
    bridge = MockBridge()
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    log = SessionLog(Path(cfg.session_dir) / f"demo-{stamp}.jsonl")
    relay = Relay(cfg, bridge, OpenWebUIConductor(cfg), log=log)
    loop = asyncio.get_running_loop()
    print("Demo with a mock bridge. Type b1, b2, b2long, b3, b4, civet, open, quit (Enter after each).")

    def keyboard():
        for line in sys.stdin:
            word = line.strip().lower()
            if word == "quit":
                loop.call_soon_threadsafe(relay.request_stop)
                return
            if word == "open":
                loop.call_soon_threadsafe(bridge.inject, "hotkey", name="open")
            elif word in ("b1", "b2", "b3", "b4", "b2long"):
                label = word[:2].upper()
                hold = 3.5 if word == "b2long" else 0.2
                sensor = cfg.buttons.get(label) or label
                loop.call_soon_threadsafe(bridge.inject, "button", sensor=sensor, label=label, pressed=True)
                time.sleep(hold)
                loop.call_soon_threadsafe(bridge.inject, "button", sensor=sensor, label=label, pressed=False)
            elif word == "civet":
                loop.call_soon_threadsafe(bridge.inject, "civet", edge="squeeze")
            print(f"  state={relay.core.state.value} levels={relay.core.levels} commands={bridge.commands[-3:]}")

    async def frames():
        while True:
            for label in ("B1", "B2"):
                bridge.inject("frame", sensor=cfg.buttons.get(label, label), label=label)
            await asyncio.sleep(0.1)

    threading.Thread(target=keyboard, daemon=True).start()
    feeder = asyncio.create_task(frames())
    try:
        await relay.run()
    finally:
        feeder.cancel()
        log.close()
    print(f"Session log: {log.path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m relay")
    parser.add_argument("command", choices=("check-chat", "demo"))
    parser.add_argument("--config", type=Path, default=Path("relay.toml"))
    args = parser.parse_args(argv)
    if args.command == "check-chat":
        return asyncio.run(check_chat(args.config))
    return asyncio.run(demo(args.config))


if __name__ == "__main__":
    sys.exit(main())
