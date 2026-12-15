"""The relay loop end to end with a mock bridge and a scripted Master."""
import asyncio

import pytest

from relay.bridge import MockBridge
from relay.conductor import FakeConductor
from relay.config import RelayConfig
from relay.core import State
from relay.runtime import Relay
from relay.sessionlog import SessionLog

B = {"B1": "pawprint:AA:00:00:00:00:01", "B2": "pawprint:AA:00:00:00:00:02"}
DG = "dglab:BB:00:00:00:00:01:A"
SHOCK = "pishock:1:2:shock"


def config(**kw):
    return RelayConfig(buttons=dict(B), beacon="pawprint:AA:00:00:00:00:06", level_outputs=[DG],
                       pulse_output=SHOCK, ceilings={DG: 40, SHOCK: 15}, pulse_intensity=10,
                       chat_poll_s=0.05, **kw).validate()


async def stream_frames(bridge, stop):
    while not stop.is_set():
        bridge.inject("frame", sensor=B["B1"])
        bridge.inject("frame", sensor=B["B2"])
        await asyncio.sleep(0.1)


async def until(predicate, timeout=3.0):
    end = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("condition not reached")
        await asyncio.sleep(0.02)


@pytest.mark.asyncio
async def test_session_open_master_reply_and_b1_stop(tmp_path):
    bridge = MockBridge()
    master = FakeConductor({"phase": 'tone:tease | level:30 | speak "Closer."', "*": "tone:flat"})
    log = SessionLog(tmp_path / "s.jsonl")
    relay = Relay(config(), bridge, master, log=log)
    stop = asyncio.Event()
    frames = asyncio.create_task(stream_frames(bridge, stop))
    run = asyncio.create_task(relay.run())
    await asyncio.sleep(0.2)
    master.typed.append("I'm here and ready.")
    await until(lambda: ("set_level", DG, 30) in bridge.commands)
    assert relay.core.state is State.RUNNING
    assert any(e["kind"] == "say" and e["text"] == "Closer." for e in log.recent)
    bridge.inject("button", sensor=B["B1"], pressed=True)
    await until(lambda: relay.core.state is State.STOPPED)
    await until(lambda: any(c[0] == "stop_all" for c in bridge.commands))
    first_after = bridge.commands[[c[0] for c in bridge.commands].index("stop_all"):]
    assert first_after[0][0] == "stop_all"                     # stop goes out before the red light
    assert ("light", "pawprint:AA:00:00:00:00:06", "red", None, None) in bridge.commands
    await until(lambda: any("OUT OF CHARACTER" in p for p in master.posts))
    master.typed.append("end")
    await asyncio.wait_for(run, 3)
    stop.set()
    await frames
    assert relay.core.state is State.ENDED


@pytest.mark.asyncio
async def test_silent_master_gets_defaults_and_late_reply_is_ignored(tmp_path):
    bridge = MockBridge()
    master = FakeConductor({"*": "level:40 | device:pulse"}, delay=0.6)
    relay = Relay(config(decision_timeout_s=0.3), bridge, master, log=SessionLog(tmp_path / "s.jsonl"))
    stop = asyncio.Event()
    frames = asyncio.create_task(stream_frames(bridge, stop))
    run = asyncio.create_task(relay.run(duration=1.5))
    await asyncio.sleep(0.2)
    master.typed.append("hello there, ready")
    await run
    stop.set()
    await frames
    kinds = [e["kind"] for e in relay.log.recent]
    assert "conductor_absent" in kinds and "reply_late" in kinds
    assert not any(c[0] in ("set_level", "pulse") for c in bridge.commands)
    assert bridge.commands[-1][0] in ("stop_all", "light")      # closing the relay ends the session safely


@pytest.mark.asyncio
async def test_relay_close_always_stops_outputs(tmp_path):
    bridge = MockBridge()
    relay = Relay(config(require_frames=False), bridge, FakeConductor(), log=SessionLog(None))
    await relay.run(duration=0.2)
    assert ("stop_all", "end: relay closed") in bridge.commands


@pytest.mark.asyncio
async def test_a_bug_in_handling_stops_everything_and_the_loop_survives(tmp_path):
    bridge = MockBridge()
    relay = Relay(config(require_frames=False), bridge, FakeConductor(), log=SessionLog(None))

    def broken(_data):
        raise RuntimeError("boom")
    relay.core._on_civet = broken
    run = asyncio.create_task(relay.run(duration=1.0))
    await asyncio.sleep(0.1)
    relay.core.open("test")
    bridge.inject("civet", edge="squeeze")
    await until(lambda: ("stop_all", "relay internal error") in bridge.commands)
    assert relay.core.state is State.STOPPED
    bridge.inject("button", sensor=B["B1"], pressed=True)        # the bridge loop still runs
    await until(lambda: any(e["kind"] == "stop_repeat" for e in relay.log.recent))
    await run
