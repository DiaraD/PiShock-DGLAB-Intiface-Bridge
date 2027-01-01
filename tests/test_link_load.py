"""As few Bluetooth messages as possible, and a log that says what was going on when a link dropped."""
import asyncio
import queue
import time

from pishock_bridge import link_load
from pishock_bridge.dglab_connection import DGConnectionManager, RememberedDevice
from pishock_bridge.dglab_output import COYOTE3, DGOutputDriver, OPOSSUM
from pishock_bridge.dglab_pawprint import PawprintSession, cmd_mode_raw, cmd_mode_trigger
from pishock_bridge.session import story


class Client:
    def __init__(self):
        self.is_connected, self.writes = True, []

    async def write_gatt_char(self, char, data, response=False):
        self.writes.append((time.monotonic(), bytes(data)))

    async def start_notify(self, *_):
        pass


def test_a_silent_toy_gets_one_message_a_second_and_a_new_level_goes_out_at_once():
    async def go(kind):
        client = Client()
        driver = DGOutputDriver(client, kind, lambda _m: None)
        task = asyncio.create_task(driver.run())
        await asyncio.sleep(1.0)
        idle_from = time.monotonic()
        await asyncio.sleep(2.0)
        idle = len([1 for t, _ in client.writes if t > idle_from])
        since = time.monotonic()
        driver.levels["A"] = 10
        await asyncio.sleep(1.0)
        busy = [t for t, _ in client.writes if t > since]
        off = time.monotonic()
        driver.levels["A"] = 0
        await asyncio.sleep(0.9)
        zeros = [1 for t, _ in client.writes if t > off]
        client.is_connected = False
        await task
        assert 1 <= idle <= 3 if kind == OPOSSUM else idle >= 15, idle     # the Coyote keeps its full rate
        assert busy[0] - since < 0.2 and len(busy) >= 7
        assert len(zeros) >= 5                       # off is said several times, never in one packet
    asyncio.run(go(OPOSSUM))
    asyncio.run(go(COYOTE3))


def raw(pressed):
    return bytes((0xD0, 1, 0, pressed, 0, 0, 0, 0, 0))


def test_a_button_let_go_while_its_mode_changes_is_not_held_for_ever():
    seen = []
    button = PawprintSession(Client(), lambda kind, data: seen.append((kind, data)))
    button._set_pressed(True)
    button.configure({"detection": "raw"})
    button.on_notify(None, raw(0))
    assert [d["pressed"] for k, d in seen if k == "button"] == [True, False] and not button.pressed


def test_exact_mode_without_movement_reports():
    button = PawprintSession(Client(), lambda *_: None, detection="trigger")
    assert button.mode_command() == cmd_mode_trigger(1, 40)
    button.configure({"detection": "trigger", "motion_events": False})
    assert button._reconfigure and button.mode_command() == cmd_mode_trigger(1, None)
    button.configure({"detection": "raw"})
    assert button.mode_command() == cmd_mode_raw(1)


def test_only_the_buttons_a_scene_reads_are_in_movement_mode():
    book = story.parse("""title: T
[start]
task: Lie down and press button two.
ready hands-up
-> keep
[keep]
task: Keep them up.
wait 5: moved -> talk, time -> between
[between]
say: Good.
-> keep2
[keep2]
wait 5: moved -> talk, time -> talk
[talk]
say: Rest.
-> pay
[pay]
breath 20: climb all 10 to 20, squirm 30
-> hang
[hang]
task: Hang and press button two.
ready hook
wait 5: moved -> bye, time -> bye
[bye]
end""")
    assert not book.problems
    up = {"B1", "B2"}
    assert book.reads("start") == up and book.reads("keep", "hands-up") == up
    assert book.reads("between", "hands-up") == set() and book.still_counts("between")    # the angle at "ready"
    assert book.reads("talk", "hands-up") == set() and not book.still_counts("talk")
    assert book.reads("pay") == {"B2", "B4"} and book.reads("hang", "hands-up") == set()


def test_a_drop_says_what_the_links_did_and_what_was_searched_for():
    link_load._links.clear()
    one, two = link_load.link_up("AA:01", "B1"), link_load.link_up("AA:02", "Coyote")
    for _ in range(20):
        one.into()
        two.out()
    link_load.searching("Opossum")
    drop = link_load.link_down("aa:01")
    link_load.search_over()
    assert drop["device"] == "B1" and drop["got_s"] == 20 and drop["others"] == {"Coyote": [20, 0]}
    assert "searching for Opossum" in link_load.describe(drop)
    assert link_load.link_down("aa:01") is None and list(link_load.now()) == ["Coyote"]
    link_load._links.clear()


def test_a_broken_link_is_reported_and_a_released_one_is_not():
    links = []

    async def connector(address, **_kw):
        links.append(Client())
        return links[-1], "BLE"
    events = queue.Queue()
    manager = DGConnectionManager(events, RememberedDevice("AA:BB:CC:DD:EE:0E", COYOTE3, "Coyote"), True,
                                  connector=connector, retry_seconds=0.3)

    def drops(seconds):
        found, end = [], time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                kind, data = events.get(timeout=0.05)
            except queue.Empty:
                continue
            if kind == "link-drop":
                found.append(data)
        return found
    manager.start()
    assert not drops(0.8) and links
    links[0].is_connected = False
    found = drops(1.0)
    assert len(found) == 1 and found[0]["device"] == "Coyote"
    manager.release()
    assert not drops(0.8)
    manager.shutdown()


def test_others_get_a_calmer_link_and_the_coyote_keeps_the_fast_one(monkeypatch):
    import pishock_bridge.dglab_connection as dc
    from pishock_bridge.dglab_pawprint import PAWPRINT
    asked, real_sleep = [], asyncio.sleep
    monkeypatch.setattr(dc, "calm_link", lambda client: (asked.append(client) or object(), "30 to 50 ms"))
    monkeypatch.setattr(dc, "link_details", lambda client: "link every 45 ms")

    class Toy(Client):
        async def read_gatt_char(self, char):
            assert char == dc.BATTERY
            return bytes((41,))

    async def go(kind):
        monkeypatch.setattr(dc.asyncio, "sleep", lambda _s: real_sleep(0))
        events = queue.Queue()
        device = RememberedDevice("AA:BB:CC:DD:EE:0F", kind, "It")
        manager, toy = DGConnectionManager(events, device), Toy()
        manager._count_link(toy, device)
        for _ in range(20):
            await real_sleep(0)
        kept = manager._calm
        manager._link_lost()
        assert manager._calm is None
        return toy, kept, " / ".join(str(d) for _k, d in list(events.queue))
    toy, kept, log = asyncio.run(go(COYOTE3))
    assert not asked and kept is None and "battery 41 %" in log and "Battery 41 %." in log
    toy, kept, log = asyncio.run(go(OPOSSUM))
    assert asked == [toy] and kept is not None and "link every 45 ms" in log
    toy, kept, log = asyncio.run(go(PAWPRINT))
    assert asked[-1] is toy and "battery" not in log


def test_a_windows_that_cant_do_it_only_says_so():
    import pytest
    import pishock_bridge.dglab_connection as dc
    with pytest.raises(Exception):
        dc.calm_link(Client())
