"""What the device test, the calibration and the stories share: a thread that says lines, listens to the buttons,
the movement and the microphone, and drives the session's outputs. No Master.

* The buttons in ``raw_now`` are in movement mode (ten readings a second, each), the others only report presses;
  the saved mode comes back. A test keeps all its ``raw_labels`` there, a story only those its scene needs.
* In that mode a touch can count as a press, so B1 held for STOP_HOLD_S stops. The spoken safeword stops too.
* The hub allows one of these at a time, and never next to a session (``Hub.start_live``).
"""
from __future__ import annotations

import json
import queue
import statistics
import threading
import time
from collections import deque

SOURCE = "session"          # the outputs' own session permission and stop path
STOP_HOLD_S = 0.5
# A press has no minimum length: readings come 0.1 s apart, sometimes several at once, and the clock on Windows
# moves in 16 ms steps, so a real brief press can measure anything from 0 up.
BRIEF_MAX_S = 1.5


class Stopped(Exception):
    pass


def angle_gap(a, b) -> int:
    return max(abs(((x - y + 128) % 256) - 128) for x, y in zip(a, b))


def middle(angles) -> tuple:
    """The middle of several angles, also when they lie around the wrap from 127 to -128."""
    first = angles[0]
    return tuple(((round(statistics.median(((a[i] - first[i] + 128) % 256) - 128 for a in angles)) + first[i] + 128)
                  % 256) - 128 for i in range(3))


class LiveRun:
    topic = "session.live"
    name = "test"
    raw_labels: tuple = ("B1", "B2")

    def __init__(self, hub, cfg, pace: float = 1.0):
        self.hub, self.cfg, self.pace = hub, cfg, pace      # pace < 1 only in the tests
        self.buttons = {label: (cfg.buttons.get(label) or "").lower() for label in ("B1", "B2", "B3", "B4")}
        self.say_text = ""
        self.running = False
        self.error = ""
        self.alive_at = time.monotonic()                    # the hub releases everything when this stands still
        self.stalled = False
        self.raw_now: set[str] = set(self.raw_labels)       # in movement mode right now
        self.used_labels = tuple(b for b, sensor in self.buttons.items() if sensor)
        self.switched = self.used_labels                    # whose saved mode comes back afterwards
        self.seen: dict[str, float] = {}                    # label -> last sign of life, in either mode
        self.cut: set[str] = set()                          # buttons whose link Windows reported gone
        self.readings: dict[str, deque] = {b: deque(maxlen=3000) for b in self.raw_labels}
        self.presses: list[tuple[str, float, float]] = []   # (label, time, held for)
        self._down: dict[str, float] = {}
        self._spoken: dict[int, dict] = {}
        self._speaking: dict[int, float] = {}               # id -> when it began
        self._level: deque = deque(maxlen=3000)             # (time, dB, muted)
        self._heard: list[str] = []
        self.heard_at: deque = deque(maxlen=200)            # (time, what was heard)
        self._stop = threading.Event()
        self._queue: queue.Queue | None = None
        self.thread: threading.Thread | None = None

    def uses_output(self, output) -> bool:
        return output.ceiling > 0

    def snapshot(self) -> dict:
        return {"running": self.running, "say": self.say_text, "error": self.error}

    def _publish(self) -> None:
        self.hub.bus.publish(self.topic, self.snapshot())

    def run(self) -> None:
        raise NotImplementedError

    def after(self) -> None:
        """After the run (also a stopped one), before the buttons' saved mode comes back."""

    # ------------------------------------------------------------ control
    def start(self) -> None:
        self.running = True
        self._queue = self.hub.bus.subscribe(queue.Queue(maxsize=20000))
        self.thread = threading.Thread(target=self._main, daemon=True, name=f"Live-{self.name}")
        self.thread.start()

    def stop(self, reason: str = "stopped") -> None:
        """Everything off at once, from any thread."""
        if not self._stop.is_set():
            self.error = reason
        self._stop.set()
        self.outputs_off()

    def outputs_off(self) -> None:
        for step in (lambda: self.hub.release(SOURCE), lambda: self.hub.release(SOURCE + "-pulse"),
                     lambda: self.hub.pishock_stop(reason=self.name), self.hub.play_stop,
                     lambda: self.hub.clear_patterns(SOURCE)):
            try:
                step()
            except Exception:
                pass

    def _main(self) -> None:
        try:
            self._publish()
            self.run()
        except Stopped:
            pass
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {str(exc)[:160]}"
            self.hub.log(f"{self.name}: {self.error}", source="session", level="error")
        finally:
            self._levels_zero()
            self.hub.clear_patterns(SOURCE)
            try:
                self.after()
            except Exception as exc:
                self.hub.log(f"{self.name}: {type(exc).__name__}: {exc}", source="session", level="error")
            self.running, self.say_text = False, ""
            self.hub.bus.unsubscribe(self._queue)
            self.hub.live_ended()
            self.hub.push()                   # the buttons' saved mode and the outputs' permission come back
            self._publish()

    def tick(self) -> None:
        """Called all the time while waiting. A story sends its due zaps and looks at its events here."""

    # ------------------------------------------------------------ events
    def _label(self, sensor) -> str | None:
        sensor = str(sensor or "").lower()
        return next((b for b, s in self.buttons.items() if s and s == sensor), None)

    def _event(self, topic: str, data: dict) -> None:
        now = time.monotonic()
        if topic == "dglab.device-status":
            address, state = data
            label = next((b for b, s in self.buttons.items() if s and s.endswith(str(address).lower())), None)
            if label is not None:
                self.cut.discard(label) if state == "Connected" else self.cut.add(label)
            return
        if topic in ("pawprint.raw", "pawprint.heartbeat", "pawprint.button") and data.get("reason") != "disconnected":
            label = self._label(data.get("sensor"))
            if label is not None:
                self.seen[label] = now
                self.cut.discard(label)
        if topic == "pawprint.raw":
            label = self._label(data.get("sensor"))
            if label in self.readings:
                self.readings[label].append((now, tuple(data["angle"]), int(data["acceleration"])))
        elif topic == "pawprint.button":
            label = self._label(data.get("sensor"))
            if label is None:
                return
            if data.get("pressed"):
                self._down[label] = now
            elif label in self._down:
                began = self._down.pop(label)
                if data.get("reason") == "disconnected":
                    return                            # the link broke while it was held: that is no press
                self.presses.append((label, began, now - began))
        elif topic == "play.speaking":
            self._speaking.setdefault(data.get("id"), now)
        elif topic == "play.spoken":
            self._spoken[data.get("id")] = data
        elif topic == "hear.level":
            self._level.append((now, float(data.get("db", -90)), bool(data.get("muted"))))
        elif topic == "hear.text":
            text = str(data.get("text", ""))
            self._heard.append(text)
            self.heard_at.append((now, text.lower()))
            if set(text.lower().replace(",", " ").replace(".", " ").split()) & set(self.cfg.spoken_stop_words):
                self.stop("stopped by the safeword")

    def pump(self, until, seconds: float) -> bool:
        """Handle events until ``until()`` holds or the time is up. Raises Stopped on B1 held or Stop."""
        deadline = time.monotonic() + seconds
        while True:
            self.alive_at = time.monotonic()
            if self._stop.is_set():
                raise Stopped
            began = self._down.get("B1")
            if began is not None and time.monotonic() - began >= STOP_HOLD_S:
                self.stop("stopped with B1")
                raise Stopped
            self.tick()
            if until is not None and until():
                return True
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            try:
                topic, data = self._queue.get(timeout=min(0.05, left))
            except queue.Empty:
                continue
            self._event(topic, data or {})

    def wait(self, seconds: float) -> None:
        self.pump(None, seconds * self.pace)

    # ------------------------------------------------------------ helpers
    def say(self, text: str, wait: bool = True):
        """Say a line and (by default) wait until it is over. Returns (id, outcome): played | cut off | why not."""
        self.say_text = text
        self._publish()
        answer = self.hub.play_speak(text, "neutral")
        speech = answer.get("speech") if isinstance(answer, dict) else None
        if speech is None:
            return None, "audio off"
        return speech, (self.outcome(speech) if wait else "")

    def outcome(self, speech, timeout: float = 45.0) -> str:
        if not self.pump(lambda: speech in self._spoken, timeout):
            return "no report"
        data = self._spoken[speech]
        return str(data.get("error") or ("cut off" if data.get("interrupted") else "played"))

    def pressed(self, label: str, since: float) -> list[float]:
        return [held for b, began, held in self.presses
                if b == label and began >= since and held <= BRIEF_MAX_S]

    def answer(self, seconds: float = 6.0) -> int:
        """Brief B2 presses: how many came (the count ends 1.5 s after the last one). A press on the last word,
        just before the line is reported over, counts too."""
        since = time.monotonic() - 0.7 * self.pace
        if not self.pump(lambda: bool(self.pressed("B2", since)), seconds * self.pace):
            return 0
        count = 0
        while count != len(self.pressed("B2", since)):
            count = len(self.pressed("B2", since))
            self.pump(None, 1.5 * self.pace)
            self.pump(lambda: "B2" not in self._down, BRIEF_MAX_S)      # a press that has begun still counts
        return count

    def yes(self, question: str) -> bool | None:
        """One press yes, two presses no; asked once more when nothing or something else comes."""
        for attempt in range(2):
            self.say(question if attempt == 0 else "One press for yes, two presses for no.")
            count = self.answer()
            if count in (1, 2):
                return count == 1
        return None

    def outputs(self, family: str) -> list:
        return [o for o in self.cfg.outputs if o.ceiling > 0 and self.cfg.kinds.get(o.id) == family]

    def _levels_zero(self) -> None:
        try:
            self.hub.release(SOURCE)
            self.hub.release(SOURCE + "-pulse")
        except Exception:
            pass

    def _sent(self, output, percent: int) -> bool:
        """Set a level and see it in the device's own data stream."""
        self.hub.session_level(output.id, min(percent, int(output.ceiling)))

        def seen():
            return self.hub.output_level_now(output.id) > 0
        return self.pump(seen, 2.0)

    def _zap(self, output, percent: int, seconds: float) -> str:
        """Send one zap (never above the output's own limits); "" when the PiShock confirmed it, else why not."""
        try:
            future = self.hub.session_pulse(output.id, min(int(percent), int(output.ceiling)),
                                            min(float(seconds), float(output.max_seconds)))
            if future is None:
                return ""
            self.pump(future.done, 6.0)
            sent, text = future.result(timeout=0)
            return "" if sent else str(text)[:80]
        except Stopped:
            raise
        except Exception as exc:
            return f"{type(exc).__name__}: {str(exc)[:80]}"


def load_json(path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_json(path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


class PartsRun(LiveRun):
    """A run made of parts, each with a result that is kept and can be repeated alone (``_part_NAME``)."""
    PARTS: tuple = ()           # (key, title)
    MEANS: dict = {}            # key -> (what a pass means, what a failure means)
    FINISHED = "Finished. The results are on the screen."

    def __init__(self, hub, cfg, parts=None, pace: float = 1.0):
        super().__init__(hub, cfg, pace)
        self.parts = [p for p, _t in self.PARTS if parts is None or p in parts]
        self.results = self.load()
        for part in self.parts:
            self.forget(part)
        self.now_part: str | None = None

    @staticmethod
    def path():
        raise NotImplementedError

    def forget(self, part: str) -> None:
        self.results.pop(part, None)

    @classmethod
    def load(cls) -> dict:
        return load_json(cls.path())

    def snapshot(self) -> dict:
        return {"running": self.running, "part": self.now_part, "say": self.say_text, "error": self.error,
                "results": {k: dict(v) for k, v in self.results.items()}}

    def _result(self, part: str, state: str, detail: str, **numbers) -> None:
        means = self.MEANS[part][0 if state == "pass" else 1] if state in ("pass", "fail") else ""
        self.results[part] = {"state": state, "detail": detail, "means": means, "numbers": numbers,
                              "when": time.strftime("%Y-%m-%d %H:%M")}
        save_json(self.path(), self.results)
        self.hub.log(f"{self.name.capitalize()}, {dict(self.PARTS)[part]}: {state} - {detail}", source="session")
        self._publish()

    def run(self) -> None:
        for part in self.parts:
            self.now_part = part
            self._publish()
            try:
                getattr(self, f"_part_{part}")()
            except Stopped:
                raise
            except Exception as exc:
                self._result(part, "fail", f"error: {type(exc).__name__}: {str(exc)[:160]}")
            self._levels_zero()
        self.now_part = None
        self.say(self.FINISHED)

    def after(self) -> None:
        self.now_part = None
