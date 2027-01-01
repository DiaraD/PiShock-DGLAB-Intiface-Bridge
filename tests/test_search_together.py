"""Connecting like Diara's log of 2027-01-01: everything asleep, buttons woken one by one, Reconnect pressed often."""
import asyncio
import queue
import time

import pytest

import pishock_bridge.dglab_connection as dc
from pishock_bridge.dglab_connection import DGMultiConnectionManager, RememberedDevice
from pishock_bridge.dglab_pawprint import PAWPRINT

STILL_HELD: set = set()          # thinks it is connected: doesn't advertise, answers when asked by address
ADDRESSES = [f"AA:BB:CC:DD:EE:1{n}" for n in range(1, 5)]


class Button:
    def __init__(self, device, **_kw):
        self.device, self.is_connected, self.closed, self.services = device, False, 0, None
        self.talks = True

    async def connect(self):
        assert not isinstance(self.device, str), "an address makes Bleak search once more"
        if getattr(self.device, "details", "") is None and self.device.address not in STILL_HELD:
            await asyncio.sleep(0.1)
            raise OSError("nobody there")
        STILL_HELD.discard(self.device.address)
        self.is_connected = True

    async def disconnect(self):
        self.is_connected, self.closed = False, self.closed + 1

    async def start_notify(self, _char, handler):
        self.handler = handler

    async def stop_notify(self, _char):
        pass

    async def write_gatt_char(self, _char, data, response=False):
        if self.talks and hasattr(self, "handler"):
            self.handler(None, bytearray((0x51, 1, 80, 0)))


@pytest.fixture
def air(monkeypatch):
    """Devices that advertise only while awake, one search at a time."""
    awake, searches, links = set(), [], {}

    async def search(addresses, timeout):
        searches.append((time.monotonic(), set(addresses)))
        end = time.monotonic() + 0.5
        while time.monotonic() < end:
            for address in sorted(addresses & awake):
                return address, type("Device", (), {"address": address})()
            await asyncio.sleep(0.02)
        return None

    def client(device, **kw):
        made = Button(device, **kw)
        if getattr(device, "details", "") is None and device.address not in STILL_HELD:
            return made                                          # a try by address that won't work
        links.setdefault(device.address, []).append(made)
        awake.discard(device.address)
        return links[device.address][-1]
    real = dc.reconnect_remembered

    async def connect(address, **kw):
        kw["windows"] = False
        return await real(address, client_factory=client, **kw)
    monkeypatch.setattr(dc, "search_for", search)
    monkeypatch.setattr(dc, "reconnect_remembered", connect)
    monkeypatch.setattr(dc, "EAGER_GAP_S", 0.2)
    monkeypatch.setattr(dc, "EAGER_BUSY_GAP_S", 0.2)
    STILL_HELD.clear()
    for table in (dc.WANTED, dc.SEEN, dc.MISSED, dc.JUST_LOST):
        table.clear()
    dc.WAITING_FIRST.clear()
    manager = DGMultiConnectionManager(queue.Queue(), [RememberedDevice(a, PAWPRINT, f"B{n}")
                                                       for n, a in enumerate(ADDRESSES, 1)])
    manager.start()
    yield type("Air", (), {"awake": awake, "searches": searches, "links": links, "manager": manager})
    manager.shutdown(wait=3)


def until(check, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return bool(check())


def up(air, address):
    return bool(air.links.get(address)) and air.links[address][-1].is_connected


def test_a_button_that_wakes_up_is_connected_whoever_is_searching(air):
    assert until(lambda: len(air.searches) >= 2, 5)
    assert air.searches[-1][1] == set(ADDRESSES)                 # one search for all four
    for address in reversed(ADDRESSES):
        air.awake.add(address)
        assert until(lambda a=address: up(air, a), 3), address
    count = len(air.searches)
    time.sleep(1.0)
    assert len(air.searches) == count                            # nothing missing: no searching at all


def test_reconnect_never_closes_a_link_that_works(air):
    air.awake.update(ADDRESSES)
    for _ in range(5):                                           # pressed again and again while it is searching
        air.manager.reconnect(ADDRESSES[0])
        air.manager.reconnect()
        time.sleep(0.1)
    assert until(lambda: all(up(air, a) for a in ADDRESSES), 6)
    air.manager.reconnect()
    time.sleep(0.6)
    assert all(len(v) == 1 and not v[0].closed for v in air.links.values())


def test_reconnect_still_replaces_a_link_that_is_dead(air):
    air.awake.add(ADDRESSES[1])
    assert until(lambda: up(air, ADDRESSES[1]), 5)
    first = air.links[ADDRESSES[1]][0]
    first.talks = False
    time.sleep(6.3)
    air.awake.add(ADDRESSES[1])
    air.manager.reconnect(ADDRESSES[1])
    assert until(lambda: first.closed and len(air.links[ADDRESSES[1]]) == 2 and up(air, ADDRESSES[1]), 5)


def test_a_button_that_thinks_it_is_still_connected_comes_back_without_being_restarted(air):
    """Diara's B2: the link broke, the button went on blinking as if nothing was, and no search could find it."""
    b2 = ADDRESSES[1]
    air.awake.add(b2)
    assert until(lambda: up(air, b2), 5)
    STILL_HELD.add(b2)
    air.links[b2][0].is_connected = False                        # the bridge's side is gone, the button's isn't
    assert until(lambda: len(air.links[b2]) == 2 and up(air, b2), 3)
    air.links[b2][1].is_connected = False                        # this time it can only be asked for later on
    time.sleep(1.5)
    STILL_HELD.add(b2)
    assert until(lambda: len(air.links[b2]) == 3 and up(air, b2), 8)
