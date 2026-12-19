"""Bluetooth reset and the session's connect order (Diara's bridge.log, 2026-12-19)."""
import threading
import types

from pishock_bridge.hub.core import Hub
from pishock_bridge.session.setup import bluetooth_order

B1, B2, B3 = "18:25:06:06:3E:E2", "18:25:06:06:3B:60", "18:25:06:06:AA:01"
POWERBOX, OPOSSUM = "C9:2E:A4:80:C0:84", "10:51:DB:65:12:97"


def session_settings():
    return {"buttons": {"B1": f"pawprint:{B1.lower()}", "B2": f"pawprint:{B2}", "B3": "", "B4": ""},
            "outputs": [{"id": f"dglab:{OPOSSUM}:A", "name": "vibe-a", "use": False},
                        {"id": f"dglab:{POWERBOX}:A", "name": "estim-a", "use": True},
                        {"id": f"dglab:{POWERBOX}:B", "name": "estim-b", "use": True},
                        {"id": "pishock:1:2:shock", "name": "shock", "use": True}]}


def test_the_session_connects_b1_first_then_b2_then_its_outputs():
    assert bluetooth_order(session_settings()) == [(B1, "B1"), (B2, "B2"), (POWERBOX, "estim-a")]


class Inner:
    def __init__(self):
        self.auto = None

    def set_auto_connect(self, value):
        self.auto = value


class FakeMulti:
    def __init__(self, hub_state, missing=()):
        self.devices = {a: types.SimpleNamespace(label=n) for a, n in
                        [(B1, "47L120300 B1"), (B2, "47L120300 B2"), (POWERBOX, "47L121000"), (OPOSSUM, "47L127000")]}
        self.managers = {a: Inner() for a in self.devices}
        self.manual = set()
        self.calls = []
        self.state = hub_state
        self.missing = set(missing)

    def release(self, address=None):
        self.calls.append(("release", address))
        for a in ([address] if address else self.devices):
            self.state[a] = "Released"

    def reconnect(self, address=None):
        self.calls.append(("reconnect", address))
        if address not in self.missing:
            threading.Timer(0.05, lambda: self.state.__setitem__(address, "Connected")).start()


def test_reset_leaves_connected_devices_alone_and_reconnects_the_rest_in_order():
    # Diara's test: released PawPrints needed waking by hand, so a working device must never be touched.
    status = {B1: "Connected", B2: "Retry pending", POWERBOX: "Retry pending", OPOSSUM: "Retry pending"}
    logs = []
    multi = FakeMulti(status, missing={POWERBOX})
    hub = types.SimpleNamespace(ble_manager=multi, dg_status=status, _bt_reset_running=True,
                                log=lambda text, **kw: logs.append(text))
    Hub._bluetooth_reset(hub, bluetooth_order(session_settings()), settle_s=0, per_device_s=0.5)
    assert multi.calls == [("release", B2), ("release", POWERBOX), ("release", OPOSSUM),
                           ("reconnect", B2), ("reconnect", POWERBOX)]
    assert status[B1] == status[B2] == "Connected" and status[OPOSSUM] == "Released"
    assert multi.managers[B2].auto is True and multi.managers[OPOSSUM].auto is None
    assert "Bluetooth reset: B1 (47L120300 B1) is connected; left alone" in logs
    assert any(l.startswith("Bluetooth reset: B2 (47L120300 B2) connected") for l in logs)
    assert any("estim-a (47L121000) did not connect" in l for l in logs)
    assert "Bluetooth reset: left off (not used by this session): 47L127000" in logs
    assert hub._bt_reset_running is False


def test_reset_with_everything_connected_does_nothing():
    status = {a: "Connected" for a in (B1, B2, POWERBOX, OPOSSUM)}
    logs = []
    multi = FakeMulti(status)
    hub = types.SimpleNamespace(ble_manager=multi, dg_status=status, _bt_reset_running=True,
                                log=lambda text, **kw: logs.append(text))
    Hub._bluetooth_reset(hub, bluetooth_order(session_settings()), settle_s=0, per_device_s=0.5)
    assert multi.calls == [] and logs == ["Bluetooth reset: every device is connected; nothing to do"]
