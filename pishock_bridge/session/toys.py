"""What Diara has and where it sits today (``toys.json``). Stories name a place ("tip", "balls") or a toy; this
says which output that is. Nothing here limits anything: it is how a story finds the right output, and how the
checker sees that two things can't be in one place.
"""
from __future__ import annotations

from .. import models
from .live import load_json, save_json

PLACES = ("not used", "tip", "base", "balls", "inside", "ring", "thigh", "leg", "arm", "neck", "in the hand",
          "somewhere else")
HAND_TOYS = ("magic wand", "onahole", "handy", "dildo", "plug", "love balls", "cage", "cuffs", "hook")
DEFAULT = {"vibe-a": "tip", "vibe-b": "base", "estim-a": "balls", "estim-b": "ring", "shock": "thigh"}
STRENGTHS = (40, 50, 60, 70, 80, 90, 100)       # percent of what a story asks for, for vibes and e-stim
ON_PENIS = ("tip", "base")
INSIDE_TOYS = ("dildo", "plug", "love balls")


# Patterns a story may ask for on any toy; the device families call them differently.
FEELINGS = {"tide": {"opossum": "Surf Wave"}, "wave": {"opossum": "Undertow", "coyote": "Ripple"},
            "soothe": {"coyote": "Breathing"}, "rub": {"opossum": "Curve Press", "coyote": "Quick Rub"},
            "storm": {"opossum": "Aftershock", "coyote": "Rainfall"}}


def pattern_for(patterns: dict, family: str, name: str):
    """(label, key, audio) of a pattern on this device family, or None."""
    from .library import find_pattern
    return find_pattern(patterns, family, name) or find_pattern(
        patterns, family, FEELINGS.get(name.strip().lower(), {}).get(family, ""))


def path():
    return models.config_directory() / "toys.json"


def load() -> dict:
    data = load_json(path())
    strength = data.get("strength", 100)
    return {"places": dict(data.get("places") or {}), "today": [t for t in data.get("today") or [] if t in HAND_TOYS],
            "strength": strength if strength in STRENGTHS else 100}


def save(toys: dict) -> None:
    save_json(path(), toys)


def place_of(toys: dict, name: str) -> str:
    return toys["places"].get(name, DEFAULT.get(name, "somewhere else"))


def outputs_at(toys: dict, cfg, name: str, role: str = "level") -> list:
    """The outputs a story means: an output's name ("vibe-a"), a group ("vibe", "estim"), a place ("tip"), or
    "all". Outputs marked "not used" don't count."""
    name = name.lower()
    found = [o for o in cfg.outputs if o.role == role and o.ceiling > 0 and place_of(toys, o.name) != "not used"]
    if name == "all":
        return found
    return ([o for o in found if o.name == name] or [o for o in found if o.name.split("-")[0] == name]
            or [o for o in found if place_of(toys, o.name) == name])


def known_names(cfg) -> set:
    names = {o.name for o in cfg.outputs}
    return names | {n.split("-")[0] for n in names} | set(PLACES) | {"all"}


def clashes(toys: dict, cfg) -> list[str]:
    """Things that can't be in one place at the same time, in plain words."""
    today, out = set(toys["today"]), []
    used = [(o.name, place_of(toys, o.name)) for o in cfg.outputs if o.ceiling > 0]
    sleeve = [name for name, place in used if place in ON_PENIS]
    if "cage" in today and sleeve:
        out.append(f"The cage and {' and '.join(sleeve)} on the penis can't be worn together.")
    inside = [f"{name}" for name, place in used if place == "inside"] + [t for t in INSIDE_TOYS if t in today]
    if len(inside) > 1:
        out.append(f"More than one thing is set for inside: {', '.join(inside)}.")
    return out
