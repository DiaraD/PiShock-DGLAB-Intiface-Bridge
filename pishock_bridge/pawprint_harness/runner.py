"""Interactive runner for the ten PawPrint / bridge tests.

Run with nothing worn. Every step is written to a CSV event log; results come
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
VOLTAGE_EVENT = 2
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


def voltage_window() -> tuple[float, float]:
    """The window from a passed test c, else the documented default."""
    lo = status.measured("c", "window_low_v")
    hi = status.measured("c", "window_high_v")
    if lo is None or hi is None:
        return analysis.DEFAULT_WINDOW_V
    return float(lo), float(hi)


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
    async def connect(self, labels: tuple[str, ...]) -> None:
        mapping = load_buttons()
        missing = [lbl for lbl in labels if lbl not in mapping]
        if missing:
            raise SystemExit(f"No button assigned to {', '.join(missing)}. Run 'assign' first.")
        for label in labels:
            link = pp.PawPrintLink(label, mapping[label], self.log, on_disconnect=self._lost)
            self.out(f"Connecting {label} ({mapping[label]})…")
            await link.connect()
            self.links[label] = link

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


async def proc_c(h: Harness, **_):
    h.out("Test c: B6 and the test plug (CC1 to ground: open, 10 kΩ, 470 Ω). Nothing else connected.")
    await h.connect(("B6",))
    b6 = h.links["B6"]
    # Select the internal pull-up ("high level") first, then switch to raw readings.
    await b6.set_mode(pp.mode_voltage(VOLTAGE_EVENT, pullup=True, low_v=0.0, high_v=pp.VOLT_MAX), "c pull-up on")
    await asyncio.sleep(0.5)
    await b6.set_mode(pp.mode_raw(), "c raw mode")
    for name, text in (("open", "Plug in the test plug with NOTHING connected between CC1 and ground."),
                       ("10k", "Connect the 10 kΩ resistor between CC1 and ground."),
                       ("470", "Connect the 470 Ω resistor between CC1 and ground.")):
        await h.enter(text)
        await asyncio.sleep(0.5)
        h.segment_start(f"c:{name}")
        await h.wait(5)
        h.segment_end(f"c:{name}")


async def proc_ab(h: Harness, **_):
    lo, hi = voltage_window()
    h.out(f"Test a/b: B6 and the tick box in test mode. Window {lo:.2f}–{hi:.2f} V.\n"
          "For each width, set the box to a burst of 50 pulses, 1 second apart.")
    await h.connect(("B6",))
    await h.links["B6"].set_mode(pp.mode_voltage(VOLTAGE_EVENT, pullup=True, low_v=lo, high_v=hi), "ab trigger")
    for width in analysis.AB_WIDTHS_MS:
        seg = f"ab:{width}"
        await h.enter(f"Set the box to 50 pulses of {width} ms. When ready,")
        h.segment_start(seg)
        await h.enter("Start the burst now. When it has finished,")
        await asyncio.sleep(1.0)
        h.segment_end(seg)
        sent = await h.number("How many pulses did the box send?", 50)
        h.log.marker("tally", f"{seg}={sent}")


async def proc_f(h: Harness, minutes: float = 10, **_):
    lo, hi = voltage_window()
    h.out(f"Test f: B6 and the tick box in normal mode (1 Hz) for {minutes:g} minutes.")
    await h.connect(("B6",))
    await h.links["B6"].set_mode(pp.mode_voltage(VOLTAGE_EVENT, pullup=True, low_v=lo, high_v=hi), "f trigger")
    await h.enter("Plug the box into B6 in normal mode. When it is ticking,")
    h.segment_start("f:run")
    await h.wait(minutes * 60, "test f")
    h.segment_end("f:run")


async def proc_g(h: Harness, **_):
    lo, hi = voltage_window()
    h.out("Test g: B6 and the test plug with a momentary switch (CC1 to ground through 470 Ω).")
    await h.connect(("B6",))
    await h.links["B6"].set_mode(pp.mode_voltage(VOLTAGE_EVENT, pullup=True, low_v=lo, high_v=hi), "g trigger")
    await h.enter("Plug in the switch plug. You will hold the switch 10 times for 5 seconds. When ready,")
    for i in range(1, analysis.G_HOLDS + 1):
        seg = f"g:hold{i}"
        h.segment_start(seg)
        h.out(f"  Hold {i}: HOLD the switch down now…")
        await asyncio.sleep(5)
        h.log.marker("release", seg)
        h.out("  …RELEASE.")
        await asyncio.sleep(2.5)
        h.segment_end(seg)
        await asyncio.sleep(0.5)


async def proc_i(h: Harness, **_):
    lo, hi = voltage_window()
    h.out("Test i: B6 and the tick box in normal mode. Watch B6's shoulder light.")
    await h.connect(("B6",))
    b6 = h.links["B6"]
    await b6.set_mode(pp.mode_voltage(VOLTAGE_EVENT, pullup=True, low_v=lo, high_v=hi), "i trigger")
    await h.enter("Plug the box into B6 in normal mode. When it is ticking,")
    for color in analysis.I_COLORS:
        await b6.set_light(color)
        seg = f"i:{color}"
        h.segment_start(seg)
        h.out(f"  Watching {color} for 10 seconds…")
        await h.wait(10)
        h.segment_end(seg)
        h.observe(seg, "yes" if await h.yes_no(f"Did the light stay steady {color} through the ticks?") else "no")
    await b6.set_light("off")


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
    await h.enter("Charge every button fully and unplug the chargers. When ready,")
    await h.connect(labels)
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


async def proc_h(h: Harness, minutes: float = 30, **_):
    lo, hi = voltage_window()
    h.out(f"Test h: B6 with the tick box plugged in for {minutes:g} minutes, then unplugged for {minutes:g} minutes.")
    await h.connect(("B6",))
    b6 = h.links["B6"]
    await b6.set_mode(pp.mode_voltage(VOLTAGE_EVENT, pullup=True, low_v=lo, high_v=hi), "h trigger")
    for phase, text in (("plugged", "Plug the box into B6 (normal mode)."), ("unplugged", "Unplug the box from B6.")):
        await h.enter(text + " When done,")
        h.segment_start(f"h:{phase}")
        await b6.request_battery()
        end = time.monotonic() + minutes * 60
        while time.monotonic() < end:
            await h.wait(min(300, end - time.monotonic()), f"test h ({phase})")
            if b6.is_connected:
                await b6.request_battery()
        h.segment_end(f"h:{phase}")
    changed = await h.yes_no("Did B6's light or behaviour change at any point while the box was plugged in?")
    h.observe("h:light_unchanged", "no" if changed else "yes")


PROCEDURES = {"k": proc_k, "c": proc_c, "ab": proc_ab, "f": proc_f, "g": proc_g, "i": proc_i,
              "stop": proc_stop, "crash": proc_crash, "j": proc_j, "h": proc_h}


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
    out("Test   Result         When                 Summary")
    for spec in status.TESTS:
        entry = data["tests"][spec.id]
        out(f"{spec.id:<6} {entry['result']:<14} {entry.get('when', ''):<20} {entry.get('summary', '')[:90]}")
    for test_id, why in status.NOT_TESTED.items():
        out(f"{test_id:<6} {'by design':<14} {'':<20} {why[:90]}")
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
        reason = f"{type(exc).__name__}: {str(exc)[:160]}"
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
            await link.connect()
            await link.set_light("green")
            ok = await h.yes_no(f"Is the button now lit green the one you want as {label}?")
            await link.set_light("off")
            await link.close()
            if ok:
                mapping[label] = choice.address
    except Skip:
        pass
    finally:
        log.close()
    save_buttons(mapping)
    out("Saved: " + ", ".join(f"{k}={v}" for k, v in sorted(mapping.items())))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pishock_bridge.pawprint_harness",
                                     description="PawPrint and bridge test harness (run with nothing worn).")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="results and the fallbacks still in force")
    sub.add_parser("assign", help="scan and assign buttons B1..B6")
    run = sub.add_parser("run", help="run one test, 'next', or 'all' in order")
    run.add_argument("test", choices=status.ORDER + ("next", "all"))
    run.add_argument("--minutes", type=float, default=None,
                     help="override the duration of f, j or h (a shorter run cannot pass j's 2 h intent)")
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
