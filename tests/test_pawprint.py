"""PawPrint protocol, CSV log and link behaviour. No hardware accessed."""
import asyncio

import pytest

from pishock_bridge import pawprint as pp
from pishock_bridge.dglab_ble import (FoundDevice, PAWPRINT, diagnose_dglab, identify_device,
                                      identify_input_device, is_pawprint_name)
from pishock_bridge.dglab_connection import RememberedDevice, pair_initial


# ---------------------------------------------------------------- encoders vs the protocol docs
def test_press_release_matches_documented_example():
    # docs "configuration 1": event 20, trigger on release, +20/40 s/-50/40 s
    cmd = pp.cmd_mode(pp.mode_press(20, on_release=True, rise_time=20, drop_on_release=50,
                                    fall_time=20, rise_on_press=20))
    assert cmd == bytes.fromhex("5001051480143214140000000000000000")


def test_press_debounce_packing_and_lengths():
    cfg = pp.mode_press(1, activation_debounce=3, deactivation_debounce=6)
    assert cfg[2] == 0b00011110
    assert len(cfg) == 15 and len(pp.mode_none()) == 15 and len(pp.mode_raw()) == 15
    assert pp.cmd_mode(pp.mode_raw()) == bytes.fromhex("5001D001") + bytes(13)
    with pytest.raises(ValueError):
        pp.mode_press(0)            # event ids are 1..24
    with pytest.raises(ValueError):
        pp.cmd_mode(bytes(14))


def test_voltage_byte_decoding_and_no_voltage_mode():
    # D0 frames carry the unused external-input byte; it is decoded for the log only.
    assert pp.byte_to_voltage(0) == 0.0 and pp.byte_to_voltage(152) == 1.33
    assert pp.byte_to_voltage(233) == 2.1
    assert not hasattr(pp, "mode_voltage")       # the external voltage input is never configured


def test_lights_and_reserved_pairing_pattern():
    assert pp.cmd_light("green") == bytes((0x70, 0x06))
    assert pp.cmd_blink("cyan", "off", "slow") == bytes((0x70, 0x05, 0x00, 0x01))
    with pytest.raises(ValueError):
        pp.cmd_blink("blue", "white", "fast")   # the button's own pairing signal


def test_message_parsing():
    assert pp.parse(bytes.fromhex("51010364")).battery == 100
    trig = pp.parse(bytes.fromhex("5A010214"))
    assert (trig.kind, trig.event_id, trig.param) == ("trigger", 2, 20)
    assert pp.parse(bytes.fromhex("5B0102")).kind == "cancel"
    assert pp.parse(bytes.fromhex("5C010233")).param == 0x33
    raw = pp.parse(bytes.fromhex("D001050110FB0503 78".replace(" ", "")))
    assert raw.kind == "raw" and raw.pressed and raw.y == 5 and raw.x == -5 and raw.voltage == 1.05
    angles = pp.parse(bytes.fromhex("F161" "FFEC0014" "00000100" "FF000000"))
    assert angles.angle_ranges == (-10, 10, 0, 127, -128, 0)
    assert pp.parse(b"\x99").kind == "unknown"


# ---------------------------------------------------------------- CSV log
def test_event_log_round_trip(tmp_path):
    log = pp.EventLog(tmp_path / "x.csv", clock=iter([1.0, 2.0, 3.0, 4.0]).__next__)
    log.marker("segment_start", "k:trigger:slow")
    log.message("B2", pp.parse(bytes.fromhex("5A010114")))
    log.command("B2", pp.cmd_light("red"), "light")
    log.message("B6", pp.parse(bytes.fromhex("D001010000000000 78".replace(" ", ""))))
    log.close()
    rows = pp.read_log(tmp_path / "x.csv")
    assert [r["kind"] for r in rows] == ["segment_start", "trigger", "command", "raw"]
    assert rows[1]["event_id"] == 1 and rows[1]["t_mono"] == 2.0
    assert rows[3]["voltage"] == 1.05 and rows[3]["pressed"] == 0


# ---------------------------------------------------------------- link
class FakeClient:
    def __init__(self, address, disconnected_callback=None, timeout=None):
        self.address = address
        self.is_connected = False
        self.calls = []
        self.handler = None
        self.cb = disconnected_callback

    async def connect(self):
        self.is_connected = True
        self.calls.append("connect")

    async def write_gatt_char(self, char, data, response=True):
        assert char == pp.CHAR_WRITE
        self.calls.append(("write", bytes(data)))

    async def start_notify(self, char, handler):
        assert char == pp.CHAR_NOTIFY
        self.handler = handler
        self.calls.append("notify")

    async def stop_notify(self, char):
        self.calls.append("stop_notify")

    async def disconnect(self):
        self.is_connected = False
        self.calls.append("disconnect")


@pytest.mark.asyncio
async def test_link_sends_0x50_immediately_after_every_connection(tmp_path):
    log = pp.EventLog(tmp_path / "l.csv")
    clients = []

    def factory(*args, **kwargs):
        clients.append(FakeClient(*args, **kwargs))
        return clients[-1]

    link = pp.PawPrintLink("B2", "AA:BB:CC:DD:EE:01", log, client_factory=factory)
    await link.connect()
    first = clients[0].calls
    assert first[0] == "connect"
    assert first[1][0] == "write" and first[1][1][0] == 0x50      # before anything else
    assert "notify" in first and first[first.index("notify") + 1][1][0] == 0x50
    await link.set_mode(pp.mode_raw())
    await link.set_light("cyan")
    await link.reconnect()
    second = clients[1].calls
    assert second[1] == ("write", pp.cmd_mode(pp.mode_raw()))     # the current mode again
    assert ("write", pp.cmd_light("cyan")) in second               # light restored
    await link.close()
    log.close()


@pytest.mark.asyncio
async def test_link_logs_notifications_and_thins_raw_rows(tmp_path):
    log = pp.EventLog(tmp_path / "n.csv")
    link = pp.PawPrintLink("B6", "AA", log, client_factory=FakeClient)
    await link.connect()
    link.log_raw_every = 5
    for seq in range(10):
        link._notify(None, bytes((0xD0, 1, seq, 0, 0, 0, 0, 0, 120)))
    link._notify(None, bytes.fromhex("5101034B"))
    await link.close()
    log.close()
    rows = [r for r in pp.read_log(tmp_path / "n.csv") if r["source"] == "rx"]
    assert sum(r["kind"] == "raw" for r in rows) == 2
    assert link.last_battery == 0x4B


# ---------------------------------------------------------------- never an output
def test_pawprint_names_are_input_only():
    assert identify_input_device("47L120300") == PAWPRINT
    assert is_pawprint_name("47L120100")
    assert identify_device("47L120300") is None
    assert identify_device("47L121000") == "DG-LAB Coyote e-stim 3.0"
    with pytest.raises(ValueError):
        RememberedDevice("AA:BB:CC:DD:EE:01", PAWPRINT, "47L120300")


class Adv:
    def __init__(self, name):
        self.local_name = name
        self.service_uuids = ["0000180c-0000-1000-8000-00805f9b34fb"]
        self.rssi = -50


class Dev:
    def __init__(self, name, address):
        self.name = name
        self.address = address


@pytest.mark.asyncio
async def test_scan_lists_pawprints_as_inputs_never_as_outputs():
    class Scanner:
        @staticmethod
        async def discover(timeout, return_adv=True):
            return {"1": (Dev("47L120300", "AA:BB:CC:DD:EE:01"), Adv("47L120300")),
                    "2": (Dev("47L121000", "AA:BB:CC:DD:EE:02"), Adv("47L121000"))}
    report = await diagnose_dglab(5, scanner=Scanner)
    assert [d.address for d in report.matched] == ["AA:BB:CC:DD:EE:02"]
    assert report.inputs == [FoundDevice("47L120300", "AA:BB:CC:DD:EE:01", PAWPRINT)]
    reasons = {o.name: o.candidate_reason for o in report.observations}
    assert "never an output" in reasons["47L120300"]


@pytest.mark.asyncio
async def test_pairing_refuses_a_pawprint_before_connecting():
    connected = []

    class Scanner:
        @staticmethod
        async def find_device_by_address(address, timeout):
            return Dev("47L120300", address)

    def factory(*a, **k):
        connected.append(a)
        raise AssertionError("must not connect")

    with pytest.raises(ConnectionError, match="PawPrint"):
        await pair_initial("AA:BB:CC:DD:EE:01", scanner=Scanner, client_factory=factory)
    assert not connected


@pytest.mark.asyncio
async def test_discover_filters_by_name():
    class Scanner:
        @staticmethod
        async def discover(timeout, return_adv=True):
            return {"1": (Dev("47L120300", "A1"), Adv("47L120300")),
                    "2": (Dev("Other", "A2"), Adv("Other"))}
    found = await pp.discover(1, scanner=Scanner)
    assert [b.address for b in found] == ["A1"]


# ---------------------------------------------------------------- heartbeat
class PongClient(FakeClient):
    """Answers every 0x50 with a 0x51, unless muted."""
    muted = False

    async def write_gatt_char(self, char, data, response=True):
        await super().write_gatt_char(char, data, response)
        if data[0] == 0x50 and self.handler is not None and not self.muted:
            asyncio.get_running_loop().call_later(0.01, self.handler, None, bytes.fromhex("51010364"))


@pytest.mark.asyncio
async def test_ping_round_trip_keeps_the_mode(tmp_path):
    log = pp.EventLog(tmp_path / "p.csv")
    link = pp.PawPrintLink("B1", "AA", log, client_factory=PongClient)
    await link.connect()
    await link.set_mode(pp.mode_press(1))
    rtt = await link.ping(0.5)
    assert rtt is not None and rtt < 0.5
    assert link.client.calls[-1] == ("write", pp.cmd_mode(pp.mode_press(1)))   # same mode re-sent
    link.client.muted = True
    assert await link.ping(0.1) is None
    await link.close()
    assert await link.ping(0.1) is None                                        # not connected = miss
    log.close()


@pytest.mark.asyncio
async def test_ping_monitor_reports_loss_once_and_recovery(tmp_path):
    log = pp.EventLog(tmp_path / "m.csv")
    b1 = pp.PawPrintLink("B1", "A1", log, client_factory=PongClient)
    b2 = pp.PawPrintLink("B2", "A2", log, client_factory=PongClient)
    await b1.connect()
    await b2.connect()
    lost, back = [], []
    monitor = pp.PingMonitor({"B1": b1, "B2": b2}, interval=0.2, timeout=0.05, misses=2,
                             on_lost=lost.append, on_back=back.append)
    await monitor.tick()
    b1.client.muted = True
    await monitor.tick()
    assert lost == []                  # one miss is not enough
    await monitor.tick()
    await monitor.tick()
    assert lost == ["B1"]              # reported once
    b1.client.muted = False
    await monitor.tick()
    assert back == ["B1"] and monitor.missed == {"B1": 0, "B2": 0}
    with pytest.raises(ValueError):
        pp.PingMonitor({}, interval=1.0, timeout=1.0)
    await b1.close()
    await b2.close()
    log.close()


# ---------------------------------------------------------------- write mode (found on real hardware, 2026-12-15)
class NoResponseClient(FakeClient):
    """Like a real PawPrint V1.1 on Windows: 0x150A refuses an acknowledged write."""
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.modes = []

    async def write_gatt_char(self, char, data, response=True):
        self.modes.append(response)
        if response:
            class BleakGATTProtocolError(Exception):
                pass
            raise BleakGATTProtocolError(3, "GATT Protocol Error: Write Not Permitted")
        await super().write_gatt_char(char, data, response)


@pytest.mark.asyncio
async def test_link_falls_back_to_write_without_response(tmp_path):
    log = pp.EventLog(tmp_path / "w.csv")
    link = pp.PawPrintLink("B2", "AA", log, client_factory=NoResponseClient)
    await link.connect()                       # used to crash here with "Write Not Permitted"
    await link.set_light("green")
    assert link.response is False
    assert link.client.modes == [True, False, False, False]   # refused once, then always without response
    assert [c[1][0] for c in link.client.calls if isinstance(c, tuple)] == [0x50, 0x50, 0x70]
    log.close()
    assert any(r["kind"] == "write_mode" for r in pp.read_log(tmp_path / "w.csv"))


def test_write_mode_from_gatt_properties():
    class Char:
        def __init__(self, props):
            self.properties = props

    class Services:
        def __init__(self, props):
            self.props = props

        def get_characteristic(self, uuid):
            assert uuid == pp.CHAR_WRITE
            return Char(self.props)

    class Client:
        def __init__(self, props):
            self.services = Services(props)

    assert pp.write_with_response(Client(["write-without-response"])) is False
    assert pp.write_with_response(Client(["write", "write-without-response"])) is False
    assert pp.write_with_response(Client(["write"])) is True
    assert pp.write_with_response(object()) is True        # unknown: try with, fall back if refused


@pytest.mark.asyncio
async def test_other_write_errors_are_not_swallowed(tmp_path):
    class Broken(FakeClient):
        async def write_gatt_char(self, char, data, response=True):
            raise OSError("radio off")
    link = pp.PawPrintLink("B2", "AA", pp.EventLog(tmp_path / "e.csv"), client_factory=Broken)
    with pytest.raises(OSError):
        await link.connect()
