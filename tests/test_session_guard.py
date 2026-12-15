"""Bridge-side session enforcement: stopped state, ceilings, Intiface exclusion, STOP path."""
import asyncio
import queue

import pytest

from pishock_bridge.controller import Controller
from pishock_bridge.dglab_output import COYOTE3, OPOSSUM, DGOutputDriver, OutputOptions
from pishock_bridge.dglab_patterns import ChannelProfile
from pishock_bridge.intiface import VirtualDeviceManager
from pishock_bridge.models import Settings, Shocker
from pishock_bridge.session_guard import Ceilings, GuardState, SessionGuard


def guard(passed=()):
    return SessionGuard(passed_tests=lambda: set(passed))


CEIL = Ceilings(coyote_strength=12, opossum_intensity=60, shock_percent=15, pulse_ms=1000)


# ---------------------------------------------------------------- state machine
def test_transitions_and_resume_needs_confirmation():
    g, seen = guard(), []
    g.add_listener(lambda old, new, why: seen.append((old, new)))
    assert not g.session_active and not g.intiface_suppressed
    assert g.begin(CEIL)
    assert g.outputs_allowed and g.intiface_suppressed
    assert not g.begin(CEIL)                     # only from IDLE
    assert g.pause("pull burst") and g.hold_outputs and not g.outputs_allowed
    assert not g.resume("")                      # confirmation required
    assert g.resume("participant confirmed in full sentences")
    assert g.stop("B1") and g.stop("B1 again")   # repeated stop is allowed (repeats STOP)
    assert g.end()
    assert g.state is GuardState.IDLE
    assert g.intiface_suppressed                 # exposure stays off after a session
    assert g.unlock_exposure() and not g.intiface_suppressed
    assert seen[0] == (GuardState.IDLE, GuardState.RUNNING)
    assert (GuardState.STOPPED, GuardState.STOPPED) in seen


def test_broken_listener_never_blocks_a_stop():
    g = guard()
    g.add_listener(lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    g.begin(CEIL)
    assert g.stop("B1") and g.state is GuardState.STOPPED


def test_ceilings_validate_and_short_pulse_needs_the_harness():
    with pytest.raises(ValueError):
        Ceilings(coyote_strength=201).validate()
    with pytest.raises(ValueError):
        Ceilings(pulse_ms=1500).validate()
    g = guard()
    g.begin(Ceilings(5, 5, 5, pulse_ms=300))
    assert g.ceilings.pulse_ms == 1000           # not verified on the hub yet
    g2 = guard({"short_pulse"})
    g2.begin(Ceilings(5, 5, 5, pulse_ms=300))
    assert g2.ceilings.pulse_ms == 300


def test_fallbacks_pulse_and_stop_latency():
    g = guard()
    g.begin(CEIL)
    assert not g.pulse_allowed and g.stop_late_bound_ms == 1000
    g2 = guard({"k", "stop"})
    g2.begin(CEIL)
    assert g2.pulse_allowed and g2.stop_late_bound_ms == 0
    g2.pause("x")
    assert not g2.pulse_allowed


def test_console_dg_path_only_while_running():
    g, got = guard(), []
    with pytest.raises(RuntimeError):
        g.claim_dg("aa:bb:cc:dd:ee:ff", "A")
    g.begin(CEIL)
    g.claim_dg("aa-bb-cc-dd-ee-ff", "A")
    g.register_dg_sink("AA:BB:CC:DD:EE:FF", lambda ch, lvl: got.append((ch, lvl)))
    assert g.session_channels("AA:BB:CC:DD:EE:FF") == {"A"}
    assert g.set_dg_level("AA:BB:CC:DD:EE:FF", "A", 5)
    assert not g.set_dg_level("AA:BB:CC:DD:EE:FF", "B", 5)   # not claimed
    g.stop("B1")
    assert not g.set_dg_level("AA:BB:CC:DD:EE:FF", "A", 9)
    assert got == [("A", 5)]


# ---------------------------------------------------------------- DG-LAB driver
class MockBLE:
    def __init__(self, limit):
        self.is_connected, self.limit, self.writes = True, limit, []

    async def start_notify(self, char, handler):
        pass

    async def stop_notify(self, char):
        pass

    async def write_gatt_char(self, char, value, response=False):
        self.writes.append(bytes(value))
        if len(self.writes) >= self.limit:
            self.is_connected = False


@pytest.mark.asyncio
async def test_coyote_strength_capped_and_zero_while_stopped(monkeypatch):
    monkeypatch.setattr("pishock_bridge.dglab_output.TICK_SECONDS", 0)
    g = guard()
    g.begin(CEIL)
    ble = MockBLE(limit=1)
    driver = DGOutputDriver(ble, COYOTE3, lambda _: None, OutputOptions(100, 80, 30), guard=g)
    driver.update("A", 20)
    driver.update("B", 10)
    await driver.run()
    first = ble.writes[0]
    assert first[1] == 0x0F and first[2] == 12 and first[3] == 6   # scale capped at 12
    g.stop("B1")
    ble2 = MockBLE(limit=2)
    driver.client = ble2
    await driver.run()
    assert ble2.writes[0][2:4] == b"\x00\x00"                      # absolute strength 0
    assert ble2.writes[0][8:12] == bytes(4) and ble2.writes[0][16:20] == bytes(4)
    assert driver.levels == {"A": 20, "B": 10}                      # input kept, output held at 0


@pytest.mark.asyncio
async def test_coyote_profile_strength_capped(monkeypatch):
    monkeypatch.setattr("pishock_bridge.dglab_output.TICK_SECONDS", 0)
    g = guard()
    g.begin(CEIL)
    ble = MockBLE(limit=1)
    options = OutputOptions(100, 80, 30, profiles={"A": ChannelProfile(strength=150)})
    driver = DGOutputDriver(ble, COYOTE3, lambda _: None, options, guard=g)
    driver.update("A", 20)
    await driver.run()
    assert ble.writes[0][2] == 12


@pytest.mark.asyncio
async def test_opossum_intensity_capped_and_held(monkeypatch):
    monkeypatch.setattr("pishock_bridge.dglab_output.TICK_SECONDS", 0)
    g = guard()
    g.begin(CEIL)
    ble = MockBLE(limit=2)
    driver = DGOutputDriver(ble, OPOSSUM, lambda _: None, guard=g)
    driver.update("A", 20)
    driver.update("B", 3)
    await driver.run()
    assert ble.writes[0] == bytes((0xB3, 60, 30))
    g.pause("burst")
    ble2 = MockBLE(limit=2)
    driver.client = ble2
    await driver.run()
    assert ble2.writes[0] == bytes((0xB3, 0, 0))


@pytest.mark.asyncio
async def test_no_guard_means_no_change(monkeypatch):
    monkeypatch.setattr("pishock_bridge.dglab_output.TICK_SECONDS", 0)
    ble = MockBLE(limit=1)
    driver = DGOutputDriver(ble, COYOTE3, lambda _: None, OutputOptions(100, 80, 30))
    driver.update("A", 20)
    await driver.run()
    assert ble.writes[0][2] == 100


# ---------------------------------------------------------------- PiShock controller
class FakeBroker:
    def __init__(self):
        self.connected = True
        self.sent = []

    async def publish(self, dev, mode, intensity, duration):
        self.sent.append((dev.uid, mode, intensity, duration))

    async def send_stop(self, dev):
        self.sent.append((dev.uid, "stop", 0, 0))
        return True


def controller(g):
    s = Settings()
    s.devices = [Shocker(1, 2, "One"), Shocker(3, 4, "Two")]
    s.max_shock_percent = 40
    for mode in ("vibration", "beep", "shock"):
        s.set_enabled("1:2", mode, True)
    broker, logs = FakeBroker(), []
    return Controller(s, broker, lambda a, b: logs.append(b), guard=g), broker, logs


@pytest.mark.asyncio
async def test_intiface_input_refused_during_a_session():
    g = guard()
    c, broker, _ = controller(g)
    g.begin(CEIL)
    await c.command(c.settings.devices[0], "shock", 20)
    await c.command(c.settings.devices[0], "beep", 20)
    await c.test_beep(c.settings.devices[0])
    await asyncio.sleep(0.3)
    assert broker.sent == []


@pytest.mark.asyncio
async def test_session_stop_sends_stop_to_every_shocker():
    g = guard()
    c, broker, logs = controller(g)
    g.begin(CEIL)
    sent = await c.session_stop("stopped (B1)")
    assert sent == {"1:2": True, "3:4": True}
    assert [s[1] for s in broker.sent] == ["stop", "stop"]
    assert any("up to 1000 ms late" in line for line in logs)


@pytest.mark.asyncio
async def test_session_pulse_needs_test_k_and_uses_the_ceilings():
    g = guard()
    c, broker, logs = controller(g)
    g.begin(CEIL)
    assert not await c.session_pulse(c.settings.devices[0], 80)
    assert broker.sent == [] and any("test k" in line for line in logs)
    g2 = guard({"k"})
    c2, broker2, _ = controller(g2)
    g2.begin(CEIL)
    assert await c2.session_pulse(c2.settings.devices[0], 80)
    assert broker2.sent == [("1:2", "shock", 15, 1000)]       # capped to ceiling, shortest pulse
    assert not await c2.session_pulse(c2.settings.devices[0], 80)   # previous pulse still active
    g2.stop("B1")
    c2.states["1:2"].active_mode = None
    c2.states["1:2"].last_shock_at = -1e9
    assert not await c2.session_pulse(c2.settings.devices[0], 80)


def test_intiface_devices_withdrawn_during_and_after_a_session():
    g = guard()
    c, _, _ = controller(g)
    manager = VirtualDeviceManager(c.settings, c, lambda *a: None, guard=g)
    assert manager._desired()
    g.begin(CEIL)
    assert manager._desired() == {}
    g.end()
    assert manager._desired() == {}
    g.unlock_exposure()
    assert manager._desired()


# ---------------------------------------------------------------- service wiring
@pytest.mark.asyncio
async def test_service_sends_stop_on_pause_stop_end_and_begin_only():
    from pishock_bridge.service import BridgeService
    g = guard()
    svc = BridgeService(Settings(), "", guard=g)
    calls = []

    class C:
        async def session_stop(self, reason):
            calls.append(reason)

    class M:
        reconciled = 0

        async def reconcile(self):
            M.reconciled += 1

    svc.controller, svc.manager = C(), M()
    for old, new in ((GuardState.IDLE, GuardState.RUNNING), (GuardState.RUNNING, GuardState.PAUSED),
                     (GuardState.PAUSED, GuardState.RUNNING), (GuardState.RUNNING, GuardState.STOPPED),
                     (GuardState.STOPPED, GuardState.STOPPED), (GuardState.STOPPED, GuardState.IDLE),
                     (GuardState.IDLE, GuardState.IDLE)):
        await svc._apply_guard(old, new, "t")
    assert [r.split(" ")[0] for r in calls] == ["running", "paused", "stopped", "stopped", "idle"]
    assert M.reconciled == 7


# ---------------------------------------------------------------- DG-LAB worker in a session
@pytest.mark.asyncio
async def test_dg_worker_streams_claimed_channels_without_intiface():
    from pishock_bridge.dglab_connection import DGConnectionManager, RememberedDevice
    g = guard()
    dev = RememberedDevice("AA:BB:CC:DD:EE:12", OPOSSUM, "Opossum Fake")
    ble = MockBLE(limit=10_000)

    async def connector(_address, **kwargs):
        return ble, "fake BLE"

    events = queue.Queue()
    manager = DGConnectionManager(events, remembered=dev, connector=connector, guard=g, retry_seconds=0.1)
    # Exposed for Intiface, but the session must override that: an unreachable URL proves no attempt matters.
    manager.configure_outputs({"A": True, "B": True}, "ws://127.0.0.1:9", OutputOptions())
    g.begin(CEIL)
    g.claim_dg(dev.address, {"A"})
    manager.start()
    try:
        for _ in range(60):
            if g.set_dg_level(dev.address, "A", 20):
                break
            await asyncio.sleep(0.1)
        else:
            pytest.fail("console could not reach the driver")
        await asyncio.sleep(0.4)
        b3 = [w for w in ble.writes if w[0] == 0xB3]
        assert b3 and b3[-1] == bytes((0xB3, 60, 0))        # capped at the Opossum ceiling
        g.stop("B1")
        await asyncio.sleep(0.4)
        assert [w for w in ble.writes if w[0] == 0xB3][-1] == bytes((0xB3, 0, 0))
        states = []
        while not events.empty():
            states.append(events.get())
        assert not any(kind == "intiface-state" for kind, _ in states)
    finally:
        manager.shutdown()
        await asyncio.sleep(0.3)
