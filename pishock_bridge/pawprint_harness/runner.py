"""Interactive runner for the five PawPrint / bridge tests.

Run with nothing worn and nothing connected to any button. Every step is written to a CSV event log; results come
only from analysing that log (analysis.py), so any run can be re-analysed later
with ``analyse <test> <csv>``.

    python -m pishock_bridge.pawprint_harness status
    python -m pishock_bridge.pawprint_harness assign
    python -m pishock_bridge.pawprint_harness run next      (or: run k, run all)
    python -m pishock_bridge.pawprint_harness analyse k path\\to\\log.csv
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as _dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from .. import pawprint as pp
from . import analysis, status

LABELS = ("B1", "B2", "B3", "B4", "B5", "B6")
PING_IDLE_MINUTES = 3
PRESS_EVENT = 1
CRASH_MAX_LEVEL = 4        # Intiface scale 0..20 for the crash child (≤ 20 %)
CRASH_COYOTE_SCALE = 10    # Coyote "Strength at 100 %" for the crash child (device units)


class Skip(Exception):
    """The operator chose to skip this test; its fallback stays in force."""


def buttons_path() -> Path:
    return status.status_path().parent / "buttons.json"


def load_buttons() -> dict[str, str]:
    try:
        data = json.loads(buttons_path().read_text(encoding="utf-8"))
        return {k: str(v) for k, v in data.items() if k in LABELS}
    except (OSError, ValueError):
        return {}


def save_buttons(mapping: dict[str, str]) -> None:
    path = buttons_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(mapping, indent=2), encoding="utf-8")


class Harness:
    def __init__(self, log: pp.EventLog, out=print):
        self.log = log
        self.out = out
        self.links: dict[str, pp.PawPrintLink] = {}
        self._reconnects: dict[str, asyncio.Task] = {}
        self.auto_reconnect = True

    # ------------------------------------------------------------ prompts
    async def ask(self, prompt: str, default: str | None = None) -> str:
        suffix = f" [{default}]" if default is not None else ""
        answer = (await asyncio.to_thread(input, f"{prompt}{suffix} ")).strip()
        if answer.lower() == "skip":
            raise Skip()
        return answer or (default or "")

    async def yes_no(self, prompt: str) -> bool:
        while True:
            answer = (await self.ask(prompt + " (y/n, or 'skip')")).lower()
            if answer in ("y", "yes"):
                return True
            if answer in ("n", "no"):
                return False
            self.out("Please type y or n (or 'skip').")

    async def number(self, prompt: str, default: int) -> int:
        while True:
            answer = await self.ask(prompt, str(default))
            try:
                return int(answer)
            except ValueError:
                self.out("Please type a whole number.")

    async def enter(self, prompt: str) -> None:
        await self.ask(prompt + " Press Enter (or type 'skip').")

    def segment_start(self, name: str) -> None:
        self.log.marker("segment_start", name)

    def segment_end(self, name: str) -> None:
        self.log.marker("segment_end", name)

    def observe(self, key: str, value) -> None:
        self.log.marker("observation", f"{key}={value}")

    # ------------------------------------------------------------ links
    async def connect(self, labels: tuple[str, ...], attempts: int = 3, allow_partial: bool = False,
                      retry_pause: float = 3.0) -> tuple[str, ...]:
        """Connect one button at a time, each up to `attempts` times. Returns the labels connected.

        With allow_partial, a button that never answers can be left out (the operator is asked);
        otherwise it stops the test with an explanation."""
        mapping = load_buttons()
        missing = [lbl for lbl in labels if lbl not in mapping]
        if missing:
            raise SystemExit(f"No button assigned to {', '.join(missing)}. Run 'assign' first.")
        failed: dict[str, BaseException] = {}
        for label in labels:
            link = pp.PawPrintLink(label, mapping[label], self.log, on_disconnect=self._lost)
            for attempt in range(1, attempts + 1):
                self.out(f"Connecting {label} ({mapping[label]})…" + (f" try {attempt} of {attempts}"
                                                                     if attempt > 1 else ""))
                try:
                    await link.connect()
                    self.links[label] = link
                    failed.pop(label, None)
                    break
                except Exception as exc:
                    failed[label] = exc
                    self.log.state(label, "connect_failed", note=f"{type(exc).__name__}: {str(exc)[:80]}")
                    await link.close()
                    self.out(f"  {label} did not connect ({_short(exc)})")
                    if attempt < attempts:
                        await asyncio.sleep(retry_pause)
        if failed:
            names = ", ".join(failed)
            timeouts = all(isinstance(e, (asyncio.TimeoutError, TimeoutError)) for e in failed.values())
            if timeouts and self.links:
                # Found in the scan (otherwise it would be "not found") but the connection never completes
                # while others are connected: almost always the adapter's limit on simultaneous connections.
                self.out(f"Could not connect {names}, although it was found in the scan. "
                         + LIMIT_HINT.format(count=len(self.links), first=names.split(",")[0]))
            else:
                self.out(f"Could not connect {names}. " + CONNECT_HINT)
            if allow_partial and self.links:
                kept = ", ".join(self.links)
                if await self.yes_no(f"Run the test with {kept} only?"):
                    return tuple(self.links)
            first = next(iter(failed.values()))
            raise ConnectionError(f"{names} did not connect ({_short(first)})")
        return tuple(self.links)

    def _lost(self, label: str) -> None:
        if not self.auto_reconnect:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = self._reconnects.get(label)
        if task is None or task.done():
            self._reconnects[label] = loop.create_task(self._reconnect(label))

    async def _reconnect(self, label: str) -> None:
        link = self.links.get(label)
        delay = 2.0
        while self.auto_reconnect and link is not None and not link.is_connected:
            await asyncio.sleep(delay)
            try:
                await link.reconnect()     # sends the required 0x50 again
                self.log.state(label, "reconnected")
                return
            except Exception as exc:
                self.log.state(label, "reconnect_failed", note=type(exc).__name__)
                delay = min(delay * 2, 30.0)

    async def close(self) -> None:
        self.auto_reconnect = False
        for task in self._reconnects.values():
            task.cancel()
        for link in self.links.values():
            try:
                await link.set_mode(pp.mode_none(), "end of test")
                await link.set_light("off")
            except Exception:
                pass
            await link.close()

    async def wait(self, seconds: float, label: str = "") -> None:
        end = time.monotonic() + seconds
        next_report = time.monotonic() + 60
        while time.monotonic() < end:
            await asyncio.sleep(min(1.0, end - time.monotonic()))
            if label and time.monotonic() >= next_report and time.monotonic() < end:
                self.out(f"  {label}: {round((end - time.monotonic()) / 60)} min left")
                next_report += 60


# ---------------------------------------------------------------- procedures
async def proc_k(h: Harness, **_):
    h.out("Test k: B2 only. You will make three sets of presses twice: once in trigger mode, once in raw mode.\n"
          "Keep a tally by hand. If you lose count, type the number you actually made.")
    await h.connect(("B2",))
    b2 = h.links["B2"]
    sets = (("slow", "20 slow presses, about 1 second each"),
            ("normal", "20 normal presses, about 0.3 seconds each"),
            ("fast", "20 of the fastest taps you can make"))
    for mode_name, config in (("trigger", pp.mode_press(PRESS_EVENT)), ("raw", pp.mode_raw())):
        await b2.set_mode(config, f"k {mode_name} mode")
        await asyncio.sleep(0.5)
        for name, text in sets:
            seg = f"k:{mode_name}:{name}"
            await h.enter(f"[{mode_name} mode] Next: {text}. When ready,")
            h.segment_start(seg)
            await h.enter("Go. When you have finished,")
            await asyncio.sleep(0.8)   # let the last release arrive
            h.segment_end(seg)
            count = await h.number("How many did you make?", 20)
            h.log.marker("tally", f"{seg}={count}")


async def proc_ping(h: Harness, minutes: float = PING_IDLE_MINUTES, **_):
    h.out("Built-in heartbeat test: B1 and B2. Each ping re-sends the button's current 0x50 and waits for its "
          "0x51 reply.\nFirst a quiet phase with no presses, then presses while pings run every 0.5 s.")
    await h.connect(("B1", "B2"))
    for label in ("B1", "B2"):
        await h.links[label].set_mode(pp.mode_press(PRESS_EVENT), "ping: press mode")
    await asyncio.sleep(0.5)

    async def pinger(period: float):
        loop = asyncio.get_running_loop()
        next_at = loop.time()
        while True:
            await asyncio.gather(*(h.links[l].ping(analysis.PING_TIMEOUT_S) for l in ("B1", "B2")))
            next_at += period
            await asyncio.sleep(max(0.0, next_at - loop.time()))

    await h.enter(f"Quiet phase: {minutes:g} min, pings every second. Don't press anything. When ready,")
    h.segment_start("ping:idle")
    task = asyncio.create_task(pinger(1.0))
    try:
        await h.wait(minutes * 60, "quiet phase")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    h.segment_end("ping:idle")
    task = asyncio.create_task(pinger(0.5))
    try:
        for label, count in (("B2", 30), ("B1", 20)):
            seg = f"ping:press:{label}"
            await h.enter(f"Next: {count} presses on {label}, mixed: quick taps, normal presses, and a few held "
                          "about 2 seconds. When ready,")
            h.segment_start(seg)
            await h.enter("Go. When you have finished,")
            await asyncio.sleep(0.8)
            h.segment_end(seg)
            made = await h.number(f"How many presses did you make on {label}?", count)
            h.log.marker("tally", f"{seg}={made}")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def proc_stop(h: Harness, **_):
    from ..models import load_settings
    from ..pishock import Broker
    h.out("PiShock STOP test. Vibration only, never shock. The shocker must NOT be worn.")
    if not await h.yes_no("Is the shocker off the body, on a table where you can hear it?"):
        raise Skip()
    settings = load_settings()
    api_key = os.environ.get("PISHOCK_API_KEY", "")
    if not api_key:
        from ..credentials import load_api_key
        api_key = load_api_key()
    if not settings.username or not api_key or not settings.devices:
        raise SystemExit("PiShock username, API key and at least one shocker must be configured in the bridge.")
    device = settings.devices[0]
    if len(settings.devices) > 1:
        names = ", ".join(f"{i + 1}={d.name}" for i, d in enumerate(settings.devices))
        device = settings.devices[await h.number(f"Which shocker? ({names})", 1) - 1]
    if not settings.user_id:
        from ..pishock import resolve_user_id
        settings.user_id = await asyncio.to_thread(resolve_user_id, settings.username, api_key)
    broker = Broker(settings.username, api_key, settings.user_id,
                    lambda kind, msg: h.log.write("PiShock", "state", kind, note=str(msg)[:200]))
    task = asyncio.create_task(broker.run())
    try:
        for _ in range(30):
            if broker.connected:
                break
            await asyncio.sleep(0.5)
        if not broker.connected:
            raise SystemExit("PiShock broker did not connect.")

        async def publish(mode: str, intensity: int, ms: int, note: str):
            h.log.write("PiShock", "tx", mode, note=f"{note} i={intensity} d={ms}")
            await broker.publish(device, mode, intensity, ms)

        for trial in range(1, analysis.STOP_TRIALS + 1):
            await h.enter(f"Trial {trial}: a 3-second vibration, with STOP sent after 1 second. Listen.")
            h.segment_start(f"stop:trial{trial}")
            await publish("vibration", 20, 3000, f"trial {trial}")
            await asyncio.sleep(1.0)
            ok = await broker.send_stop(device)
            h.log.write("PiShock", "tx", "stop", note=f"trial {trial} dispatched={ok}")
            await asyncio.sleep(3.0)
            h.segment_end(f"stop:trial{trial}")
            cut = await h.yes_no("Did the vibration end at about 1 second, well before 3 seconds?")
            h.observe(f"stop:trial{trial}", "yes" if cut else "no")
        await h.enter("Short pulse: a 1000 ms vibration, then a 300 ms vibration. Listen.")
        await publish("vibration", 20, 1000, "reference 1000 ms")
        await asyncio.sleep(3.0)
        await publish("vibration", 20, 300, "short 300 ms")
        await asyncio.sleep(2.0)
        honoured = await h.yes_no("Was the second vibration clearly shorter than the first?")
        h.observe("short:honoured", "yes" if honoured else "no")
    finally:
        broker.request_shutdown()
        if broker.ws is not None:
            await broker.ws.close()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def proc_crash(h: Harness, **_):
    from ..models import load_settings
    from ..dglab_connection import RememberedDevice
    h.out("Bridge crash test. Nothing worn. CLOSE the bridge app first: a controller accepts one connection.")
    remembered = [RememberedDevice.parse(d) for d in load_settings().dglab_remembered_devices]
    for kind_key, kind in (("opossum", "Opossum vibration controller (V1)"), ("coyote", "DG-LAB Coyote e-stim 3.0")):
        device = next((d for d in remembered if d.kind == kind), None)
        if device is None or not await h.yes_no(f"Test the {kind} now?"):
            if await h.yes_no(f"Is the {kind} left out of sessions?"):
                h.observe(f"crash:{kind_key}:not_used", "yes")
                continue
            raise Skip()
        h.segment_start(f"crash:{kind_key}")
        child = subprocess.Popen([sys.executable, "-m", "pishock_bridge.pawprint_harness", "crash-child",
                                  "--address", device.address, "--kind", kind_key, "--level", "2"],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                 cwd=str(Path(__file__).resolve().parents[2]))
        try:
            started = await asyncio.to_thread(_wait_for_line, child, "STREAMING", 45.0)
            if not started:
                raise SystemExit(f"The crash child did not start streaming to the {kind}.")
            await asyncio.sleep(3.0)
            running = await h.yes_no(f"Is the {kind} running now (audible, or its indicator lit)?")
            h.observe(f"crash:{kind_key}:running", "yes" if running else "no")
            h.log.marker("kill", kind_key)
            child.kill()                 # abrupt: TerminateProcess / SIGKILL, no cleanup
            killed_at = time.monotonic()
            h.out("  The process was killed just now.")
            answer = await h.ask("About how many seconds until it stopped? (a number, or 'no' if still running)")
            h.observe(f"crash:{kind_key}:seconds", answer or "no")
            h.log.marker("note", f"answer given {time.monotonic() - killed_at:.1f}s after kill")
        finally:
            if child.poll() is None:
                child.kill()
            h.segment_end(f"crash:{kind_key}")


def _wait_for_line(child: subprocess.Popen, needle: str, timeout: float) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        line = child.stdout.readline()
        if not line:
            if child.poll() is not None:
                return False
            continue
        if needle in line:
            return True
    return False


async def proc_j(h: Harness, minutes: float = 120, **_):
    labels = tuple(lbl for lbl in LABELS if lbl in load_buttons())
    h.out(f"Test j: {', '.join(labels)} in raw mode for {minutes:g} minutes (raw mode uses more power).")
    h.out("Close the bridge app and the DG-LAB app first: a button accepts one Bluetooth connection.")
    await h.enter("Charge every button fully and unplug the chargers. When ready,")
    labels = await h.connect(labels, allow_partial=True)
    for label in labels:
        h.links[label].log_raw_every = 50          # one raw row per 5 s per button keeps the CSV small
        await h.links[label].set_mode(pp.mode_raw(), "j raw mode")
    h.segment_start("j:run")
    for label in labels:
        await h.links[label].request_battery()
    end = time.monotonic() + minutes * 60
    while time.monotonic() < end:
        await h.wait(min(300, end - time.monotonic()), "test j")
        for label in labels:
            if h.links[label].is_connected:
                await h.links[label].request_battery()   # re-sends raw mode; the reply is 0x51
    h.segment_end("j:run")


CAP_HOLD_MINUTES = 5


class DeviceLink:
    """A plain Bluetooth connection to a non-PawPrint device (Powerbox, Opossum, civet).

    Nothing is ever written to it: the capacity test only connects and watches the link, so no
    output can start."""

    def __init__(self, label: str, address: str, log: pp.EventLog, client_factory=None):
        self.label, self.address, self.log = label, address, log
        self.client_factory = client_factory
        self.client = None

    @property
    def is_connected(self) -> bool:
        return bool(self.client is not None and self.client.is_connected)

    def _disconnected(self, _client=None) -> None:
        self.log.state(self.label, "disconnected")

    async def connect(self, timeout: float = 20.0) -> None:
        target = self.address
        if self.client_factory is None:
            from bleak import BleakClient, BleakScanner
            self.client_factory = BleakClient
            found = await BleakScanner.find_device_by_address(self.address, timeout=timeout)
            if found is None:
                raise ConnectionError(f"{self.label} not found in {timeout:g} s of scanning")
            target = found
        self.client = self.client_factory(target, disconnected_callback=self._disconnected, timeout=timeout)
        await self.client.connect()
        self.log.state(self.label, "connected", note=self.address)

    async def close(self) -> None:
        client, self.client = self.client, None
        if client is not None:
            try:
                await client.disconnect()
            except Exception:
                pass


def session_devices() -> list[tuple[str, str]]:
    """(label, address) of the DG-LAB devices the bridge remembers, PawPrints excluded (they come from the
    button assignment). Labels like "Powerbox", "Opossum", "civet"."""
    from ..models import load_settings
    from ..dglab_connection import RememberedDevice
    from ..dglab_pawprint import PAWPRINT
    out, seen = [], set()
    for data in load_settings().dglab_remembered_devices:
        try:
            device = RememberedDevice.parse(data)
        except Exception:
            continue
        if device.kind == PAWPRINT or device.address.upper() in seen:
            continue
        seen.add(device.address.upper())
        out.append(((device.label or device.kind).replace(",", " "), device.address))
    return out


async def proc_cap(h: Harness, minutes: float = CAP_HOLD_MINUTES, device_factory=None, **_):
    buttons = load_buttons()
    labels = tuple(lbl for lbl in LABELS if lbl in buttons)
    others = session_devices()
    h.out("Bluetooth capacity: connect every device a session uses, one at a time, then keep them all "
          f"connected for {minutes:g} min while the buttons are pinged and pressed.\n"
          "Nothing is driven: the Powerbox, Opossum and civet are only connected, never sent anything.")
    h.out("Devices: " + ", ".join([f"{lbl}" for lbl in labels] + [name for name, _a in others]))
    if not labels and not others:
        raise SystemExit("Nothing to connect: assign the buttons ('assign') and pair the devices in the bridge.")
    await h.enter("Close the bridge app and the DG-LAB app, switch every device on, nothing worn. When ready,")
    h.auto_reconnect = False                    # a drop must show, not be repaired
    attempted = list(labels) + [name for name, _a in others]
    h.observe("cap:devices", ",".join(attempted))
    h.observe("cap:buttons", ",".join(labels))
    connected, failed = [], []
    for label in labels:                        # the buttons first: they matter most
        try:
            await h.connect((label,), attempts=2, retry_pause=2.0)
            connected.append(label)
        except ConnectionError:
            failed.append(label)
    device_links: dict[str, DeviceLink] = {}
    for name, address in others:
        link = (device_factory or DeviceLink)(name, address, h.log)
        ok = False
        for attempt in range(1, 3):
            h.out(f"Connecting {name} ({address})…" + (" try 2 of 2" if attempt > 1 else ""))
            try:
                await link.connect()
                ok = True
                break
            except Exception as exc:
                h.log.state(name, "connect_failed", note=f"{type(exc).__name__}: {str(exc)[:80]}")
                h.out(f"  {name} did not connect ({_short(exc)})")
                await link.close()
                await asyncio.sleep(2.0)
        if ok:
            device_links[name] = link
            connected.append(name)
        else:
            failed.append(name)
    h.observe("cap:connected", ",".join(connected))
    h.observe("cap:failed", ",".join(failed))
    h.out(f"Connected {len(connected)} of {len(attempted)} at once" + (f"; not: {', '.join(failed)}" if failed else "")
          + ".")
    try:
        if not connected:
            return
        for label in [l for l in labels if l in h.links]:
            await h.links[label].set_mode(pp.mode_press(PRESS_EVENT), "cap: press mode")

        async def pinger():
            while True:
                for label in [l for l in labels if l in h.links]:
                    rtt = await h.links[label].ping(analysis.PING_TIMEOUT_S)
                    h.log.marker("ping_result", "miss" if rtt is None else f"{rtt:.3f}", button=label)
                await asyncio.sleep(1.0)
        h.segment_start("cap:hold")
        task = asyncio.create_task(pinger())
        try:
            pressable = [l for l in labels if l in h.links]
            if pressable:
                h.segment_start("cap:presses")
                await h.enter(f"Everything is connected. Press each button once now: {', '.join(pressable)}. "
                              "When you have,")
                await asyncio.sleep(0.8)
                h.segment_end("cap:presses")
            await h.wait(minutes * 60, "holding everything connected")
            dropped = [n for n, link in list(h.links.items()) + list(device_links.items()) if not link.is_connected]
            if dropped:
                h.out(f"  Dropped during the hold: {', '.join(dropped)}")
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            h.segment_end("cap:hold")
    finally:
        for link in device_links.values():
            await link.close()


PROCEDURES = {"k": proc_k, "ping": proc_ping, "stop": proc_stop, "crash": proc_crash, "cap": proc_cap,
              "j": proc_j}


# ---------------------------------------------------------------- crash child
async def crash_child(address: str, kind: str, level: int) -> None:
    """Stream a low, fixed level to one controller until this process is killed."""
    from ..dglab_connection import reconnect_remembered
    from ..dglab_output import DGOutputDriver, OutputOptions, OPOSSUM, COYOTE3
    level = max(0, min(int(level), CRASH_MAX_LEVEL))
    kind_name = {"opossum": OPOSSUM, "coyote": COYOTE3}[kind]
    client, method = await reconnect_remembered(address, windows=(sys.platform == "win32"))
    options = OutputOptions(coyote_max_strength=CRASH_COYOTE_SCALE)
    driver = DGOutputDriver(client, kind_name, lambda m: print(m, flush=True), options)
    driver.update("A", level)
    driver.update("B", level)
    announced = False

    def frame(_info):
        nonlocal announced
        if not announced:
            announced = True
            print("STREAMING", flush=True)
    driver.on_frame = frame
    await driver.run()


# ---------------------------------------------------------------- commands
def print_status(out=print) -> None:
    data = status.load_status()
    out("Test    Result         When                 Summary")
    for spec in status.TESTS:
        entry = data["tests"][spec.id]
        out(f"{spec.id:<7} {entry['result']:<14} {entry.get('when', ''):<20} {entry.get('summary', '')[:90]}")
    for test_id, why in status.NOT_TESTED.items():
        out(f"{test_id:<7} {'not used':<14} {'':<20} {why[:90]}")
    out("\nFallbacks in force:")
    for test_id, fallback in status.active_fallbacks():
        out(f"  [{test_id}] {fallback}")
    nxt = status.next_pending()
    out(f"\nNext test: {nxt}" if nxt else "\nAll tests have passed.")


def new_log(test_id: str) -> pp.EventLog:
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    return pp.EventLog(status.logs_directory() / f"{test_id}-{stamp}.csv")


def analyse_and_record(test_id: str, log_path: Path, out=print) -> analysis.Analysis:
    rows = pp.read_log(log_path)
    result = analysis.analyse(test_id, rows)
    status.record(test_id, result.result, result.summary, result.measured, str(log_path))
    out(f"\n[{test_id}] {result.result.upper()}: {result.summary}")
    if result.result != "pass":
        out(f"Fallback stays in force: {status.SPECS[test_id].fallback}")
    return result


async def run_test(test_id: str, minutes: float | None = None, out=print) -> analysis.Analysis | None:
    spec = status.SPECS[test_id]
    earlier = [t for t in status.ORDER[:status.ORDER.index(test_id)]
               if status.load_status()["tests"][t]["result"] != "pass"]
    out(f"\n=== Test {spec.id}: {spec.title} ===\n{spec.question}\nNeeds: {spec.needs}. About {spec.minutes} min."
        f"\nDecides: {spec.gates}.\nNothing may be worn during any test. Type 'skip' at any prompt to skip.")
    if earlier:
        out(f"Note: earlier tests not yet passed: {', '.join(earlier)} (the order is k first, j and h last).")
    log = new_log(test_id)
    h = Harness(log, out)
    kwargs = {"minutes": minutes} if minutes is not None else {}
    try:
        await PROCEDURES[test_id](h, **kwargs)
    except Skip:
        log.marker("skipped", test_id)
        status.record(test_id, "skipped", "Skipped by the operator.", {}, str(log.path))
        out(f"[{test_id}] skipped. Fallback stays in force: {spec.fallback}")
        return None
    except Exception as exc:           # a failed connection or command: record it, keep the fallback
        reason = _short(exc)
        log.marker("error", reason)
        status.record(test_id, "inconclusive", f"The run stopped with an error ({reason}).", {}, str(log.path))
        out(f"[{test_id}] stopped with an error ({reason}). Fallback stays in force: {spec.fallback}")
        return analysis.Analysis("inconclusive", reason)
    finally:
        await h.close()
        log.close()
    return analyse_and_record(test_id, log.path, out)


async def assign(out=print) -> None:
    out("Scanning for PawPrint buttons (8 s)… switch them all on.")
    found = await pp.discover()
    if not found:
        out("No PawPrint buttons found.")
        return
    for i, b in enumerate(found, 1):
        out(f"  {i}. {b.name}  {b.address}  RSSI {b.rssi}")
    mapping = load_buttons()
    log = new_log("assign")
    h = Harness(log, out)
    try:
        for label in LABELS:
            answer = (await h.ask(f"Number for {label} (Enter = keep {mapping.get(label, 'none')}, '-' = none):")).strip()
            if answer == "-":
                mapping.pop(label, None)
                continue
            if not answer:
                continue
            try:
                choice = found[int(answer) - 1]
            except (ValueError, IndexError):
                out("Not a number from the list; keeping the old assignment.")
                continue
            link = pp.PawPrintLink(label, choice.address, log)
            out(f"Connecting to {choice.address}… (up to 15 s)")
            try:
                await link.connect()
                await link.set_light("green")
            except Exception as exc:
                await link.close()
                out(f"Could not use that button: {_friendly(exc)}")
                out("Nothing was assigned. Fix that, then run 'assign' again.")
                continue
            ok = await h.yes_no(f"Is the button now lit green the one you want as {label}?")
            try:
                await link.set_light("off")
            except Exception:
                pass
            await link.close()
            if ok:
                mapping[label] = choice.address
    except Skip:
        pass
    finally:
        log.close()
    save_buttons(mapping)
    out("Saved: " + ", ".join(f"{k}={v}" for k, v in sorted(mapping.items())))


CONNECT_HINT = ("A button accepts one Bluetooth connection at a time: close the bridge app and the DG-LAB app "
                "(or switch off the powerbox) so nothing else holds it, press the button once to wake it, "
                "keep it within a few metres, and try again.")


LIMIT_HINT = ("{count} buttons are already connected, so this is most likely the Bluetooth adapter's limit on "
              "simultaneous connections (many built-in adapters take only 3-4, and every other connected Bluetooth "
              "device counts: headphones, controllers, the powerbox). Disconnect other Bluetooth devices in Windows, "
              "or plug in a separate USB Bluetooth 5 adapter. To confirm, check the button on its own: "
              "python -m pishock_bridge.pawprint_harness check {first}")


def _short(exc: BaseException) -> str:
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "timed out"
    return f"{type(exc).__name__}: {str(exc)[:100]}" if str(exc) else type(exc).__name__


def _friendly(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {str(exc)[:160]}"
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)) or "not found" in str(exc).lower():
        return (text + "\n  It did not answer in time. Is it switched on, and NOT connected to the powerbox or "
                "the DG-LAB app? A button accepts one Bluetooth connection.")
    return text


async def check(label: str | None = None, seconds: float = 60.0, out=print) -> bool:
    """Quick look at one button: connect, light, battery, live presses. Not graded."""
    mapping = load_buttons()
    if not mapping:
        out("No button assigned yet. Run 'assign' first.")
        return False
    label = label or ("B2" if "B2" in mapping else sorted(mapping)[0])
    if label not in mapping:
        out(f"No button assigned to {label}. Assigned: {', '.join(sorted(mapping))}.")
        return False
    log = new_log("check")
    seen = {"frames": 0, "presses": 0, "battery": None, "pressed": False}

    def on_message(_label, msg):
        if msg.kind == "battery" and msg.battery is not None and msg.battery != seen["battery"]:
            seen["battery"] = msg.battery
            out(f"  Battery: {msg.battery}%")
        elif msg.kind == "raw":
            seen["frames"] += 1
            if msg.pressed and not seen["pressed"]:
                seen["presses"] += 1
                out(f"  PRESSED   (press {seen['presses']})")
            elif not msg.pressed and seen["pressed"]:
                out("  released")
            seen["pressed"] = bool(msg.pressed)

    link = pp.PawPrintLink(label, mapping[label], log, on_message=on_message)
    ok = False
    try:
        out(f"Connecting to {label} ({mapping[label]})… (up to 15 s)")
        await link.connect()
        await link.set_light("green")
        await link.set_mode(pp.mode_raw(), "check: raw mode")
        out(f"Connected; its light should now be green. Press it a few times. Watching for {seconds:g} s "
            "(Ctrl+C stops early).")
        await asyncio.sleep(seconds)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    except Exception as exc:
        out(f"Stopped: {_friendly(exc)}")
    finally:
        try:
            await link.set_mode(pp.mode_none(), "check: end")
            await link.set_light("off")
        except Exception:
            pass
        await link.close()
        log.close()
        mode = {None: "unknown", True: "with response", False: "without response"}[link.response]
        out(f"\nSummary for {label}: {seen['frames']} sensor reports, {seen['presses']} presses seen, "
            f"battery {seen['battery'] if seen['battery'] is not None else 'not reported'}"
            f"{'%' if seen['battery'] is not None else ''}, writes {mode}.")
        if seen["frames"] and seen["presses"]:
            ok = True
            out("OK: the PC can talk to this button and sees its presses. Next: 'run k'.")
        elif seen["frames"]:
            out("The button reports, but no press was seen. Did you press it during the check?")
        else:
            out("No sensor reports arrived. Send the log below to Claude.")
        out(f"Log: {log.path}")
    return ok


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pishock_bridge.pawprint_harness",
                                     description="PawPrint and bridge test harness (run with nothing worn).")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="results and the fallbacks still in force")
    sub.add_parser("assign", help="scan and assign buttons B1..B6")
    chk = sub.add_parser("check", help="quick look at one button: light, battery, live presses (not graded)")
    chk.add_argument("button", nargs="?", choices=LABELS, help="default: B2, or the only one assigned")
    chk.add_argument("--seconds", type=float, default=60.0)
    run = sub.add_parser("run", help="run one test, 'next', or 'all' in order")
    run.add_argument("test", choices=status.ORDER + ("next", "all"))
    run.add_argument("--minutes", type=float, default=None,
                     help="override the quiet phase of 'ping' or the length of 'j' (for a dry run)")
    an = sub.add_parser("analyse", help="re-analyse a CSV log and record the result")
    an.add_argument("test", choices=status.ORDER)
    an.add_argument("csv", type=Path)
    child = sub.add_parser("crash-child", help=argparse.SUPPRESS)
    child.add_argument("--address", required=True)
    child.add_argument("--kind", choices=("opossum", "coyote"), required=True)
    child.add_argument("--level", type=int, default=2)
    args = parser.parse_args(argv)

    if args.command == "status":
        print_status()
    elif args.command == "assign":
        asyncio.run(assign())
    elif args.command == "check":
        try:
            asyncio.run(check(args.button, args.seconds))
        except KeyboardInterrupt:
            pass
    elif args.command == "analyse":
        analyse_and_record(args.test, args.csv)
    elif args.command == "crash-child":
        asyncio.run(crash_child(args.address, args.kind, args.level))
    elif args.command == "run":
        if args.test == "all":
            # In order; passed and skipped tests are not repeated (use 'run <test>' to retry one).
            for test_id in status.ORDER:
                if status.load_status()["tests"][test_id]["result"] in ("pass", "skipped"):
                    continue
                result = asyncio.run(run_test(test_id, args.minutes))
                if result is not None and result.result != "pass":
                    print(f"Stopping 'run all' at {test_id}. Fix the problem and run it again, "
                          "or type 'skip' at its first prompt to move on (its fallback stays).")
                    break
        else:
            test_id = status.next_pending() if args.test == "next" else args.test
            if test_id is None:
                print("All tests have passed.")
            else:
                asyncio.run(run_test(test_id, args.minutes))
        print()
        print_status()
    return 0
