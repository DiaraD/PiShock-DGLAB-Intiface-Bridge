"""How strong everything may get, set by hand before a story (Stories -> Strengths), and a button to feel a number.

The numbers live where Get ready puts its own (ready.json), so measuring and typing are two ways to the same thing and
the last one counts. Nothing here needs a button or the voice, and how the hands are held stays as it was measured.
"""
from __future__ import annotations

import time

from .live import LiveRun, load_json, save_json
from .ready import results_path

TRY_S = 4.0


def family(cfg, output) -> str:
    """vibe | estim | zap | "" (nothing to set)."""
    if output.ceiling <= 0:
        return ""
    if output.role == "pulse" and output.id.startswith("pishock:"):
        return "zap"
    if output.role != "level" or not output.id.startswith("dglab:"):
        return ""
    return "estim" if cfg.kinds.get(output.id) == "coyote" else "vibe"


def _feel(data: dict, part: str, name: str) -> dict:
    return dict(((data.get(part) or {}).get("numbers", {}).get("feel") or {}).get(name) or {})


def zap_numbers(data: dict, cfg, output) -> dict:
    """{"felt", "top", "seconds"}: the weakest and the strongest zap of a story, and how long one is."""
    measured = (data.get("zaps") or {}).get("numbers", {})
    measured = measured if measured.get("real") else {}      # older numbers were cut by the PiShock page unnoticed
    top = min(int(output.ceiling), int(measured.get("top") or output.ceiling))
    return {"felt": min(top, int(measured.get("sting") or cfg.pulse_intensity)), "top": top,
            "seconds": min(float(output.max_seconds), float(measured.get("seconds") or cfg.pulse_seconds))}


def numbers(data: dict, cfg, output) -> dict:
    """What a story uses for this output right now, in percent: {"felt", "good"?, "top", "seconds"?}."""
    kind, ceiling = family(cfg, output), int(output.ceiling)
    if kind == "zap":
        return zap_numbers(data, cfg, output)
    if kind == "estim":
        got = _feel(data, "estim", output.name) or {"felt": min(5, ceiling), "good": round(ceiling / 2), "top": ceiling}
        return {k: min(ceiling, int(got[k])) for k in ("felt", "good", "top")}
    got = _feel(data, "vibes", output.name)
    return {"felt": min(ceiling, int(got.get("felt", 5))), "top": min(ceiling, int(got.get("top", ceiling)))}


def load() -> dict:
    return load_json(results_path())


def put(cfg, output, **values) -> dict:
    """Save what was typed for one output; returns what counts now. Out of order (weakest above strongest) is put in
    order around the number that was typed last."""
    data = load()
    kind, now = family(cfg, output), numbers(data, cfg, output)
    low, high = (1 if kind == "zap" else 0), int(output.ceiling)
    for key, value in values.items():
        now[key] = (round(max(0.1, min(float(output.max_seconds), float(value))), 1) if key == "seconds"
                    else max(low, min(high, round(float(value)))))
        order = [k for k in ("felt", "good", "top") if k in now]
        if key in order:
            for k in order[:order.index(key)]:
                now[k] = min(now[k], now[key])
            for k in order[order.index(key) + 1:]:
                now[k] = max(now[k], now[key])
    part = {"zap": "zaps", "estim": "estim", "vibe": "vibes"}[kind]
    entry = dict(data.get(part) or {})
    told = dict(entry.get("numbers") or {})
    if kind == "zap":
        told = {"sting": now["felt"], "top": now["top"], "seconds": now["seconds"], "real": True}
        detail = f"{now['felt']} to {now['top']} % for {now['seconds']:g} s"
    else:
        told["feel"] = {**(told.get("feel") or {}), output.name: now}
        detail = "; ".join(f"{name} {n['felt']} to {n['top']} %" for name, n in told["feel"].items())
    data[part] = {**entry, "state": "pass", "detail": f"set by hand: {detail}", "means": "", "numbers": told}
    save_json(results_path(), data)
    return now


class TryOut(LiveRun):
    """One output at one strength for a few seconds, or one zap. No voice; B1 held and Stop end it at once."""
    topic = "session.try"
    name = "try"
    raw_labels = ()

    def __init__(self, hub, cfg, output_id: str, percent: int, seconds: float = TRY_S, pace: float = 1.0):
        super().__init__(hub, cfg, pace)
        self.output = cfg.output(output_id)
        if self.output is None or not family(cfg, self.output):
            raise ValueError("this output isn't set up on the Session page")
        if not hub.output_connected(output_id):
            raise RuntimeError(f"{self.output.name} is not connected")
        self.used_labels = self.switched = ()             # the buttons stay as they are
        self.really = ""
        self.percent, self.seconds = min(int(percent), int(self.output.ceiling)), float(seconds)

    def uses_output(self, output) -> bool:
        return output is self.output

    def snapshot(self) -> dict:
        return {**super().snapshot(), "output": self.output.name, "percent": self.percent, "really": self.really}

    def _look(self) -> str:
        """What the Coyote itself says it gives, in its own numbers (0..200)."""
        _family, device, channel = self.output.id.split(":")[0], self.output.id[6:-2].upper(), self.output.id[-1]
        frame = self.hub.dg_frame.get(device) or {}
        if not frame.get("actual"):
            return ""
        place = "AB".index(channel)
        asked, gives = frame["asked"][place], frame["actual"][place]
        return (f"asked {asked}, the Coyote gives {gives}" + (": its own limit holds it there" if gives < asked else ""))

    def run(self) -> None:
        self.say_text = f"{self.output.name}: {self.percent} %"
        self._publish()
        if family(self.cfg, self.output) == "zap":
            problem = self._zap(self.output, self.percent, self.seconds)
            if problem:
                self.error = f"the zap did not arrive: {problem}"
            return
        self.hub.session_level(self.output.id, self.percent)
        if family(self.cfg, self.output) == "estim":
            until = time.monotonic() + self.seconds * self.pace
            self.wait(min(1.5, self.seconds))
            self.really = self._look()
            self.hub.log(f"Try {self.output.name} {self.percent} %: {self.really or 'the Coyote did not answer'}",
                         source="session")
            self._publish()
            self.pump(None, max(0.0, until - time.monotonic()))
            return
        self.wait(self.seconds)
