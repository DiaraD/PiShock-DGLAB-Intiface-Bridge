"""Connecting like Diara's log of 2027-01-01: everything asleep, buttons woken one by one, Reconnect pressed often."""
import asyncio
import queue
import time

import pytest

import pishock_bridge.dglab_connection as dc
from pishock_bridge.dglab_connection import DGMultiConnectionManager, RememberedDevice
from pishock_bridge.dglab_pawprint import PAWPRINT

ADDRESSES = [f"AA:BB:CC:DD:EE:1{n}" for n in range(1, 5)]


class Button:
    def __init__(self, device, **_kw):
        self.device, self.is_connected, self.closed, self.services = device, False, 0, None
        self.talks = True

    async def connect(self):
        assert not isinstance(self.device, str), "an address makes Bleak search once more"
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
        links.setdefault(device.address, []).append(Button(device, **kw))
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
    for table in (dc.WANTED, dc.SEEN, dc.MISSED):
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
