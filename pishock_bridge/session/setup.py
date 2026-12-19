"""The Session page's checklist: what the bridge already knows, turned into session settings.

Nothing is typed. Buttons come from the paired PawPrints, outputs from the
remembered DG-LAB devices (Coyote/Powerbox, Opossum) and the PiShock
shockers, the civet from the paired civet. There are four buttons: B1 stop,
B2 response, B3 and B4 the pull buttons (D-rings; they still press like the
others). A first guess for which PawPrint is which comes from the button-test
assignment (if the PawPrint tests were run) or from each PawPrint's colour
number on the Dashboard; the page lets you change it.

The checklist also counts the Bluetooth devices a session uses against the
adapter's limit (Session page, default 7) and says what to leave out; it warns,
it doesn't block.
"""
from __future__ import annotations

import json

from ..dglab_civet import CIVET
from ..dglab_output import COYOTES, OPOSSUM
from ..dglab_pawprint import PAWPRINT
from ..hub.ids import dglab_output, pishock_output, sensor_id
from ..models import config_directory

DEFAULT_CEILING = {"estim": 30, "vibe": 60, "shock": 15, "buzz": 40}
LABELS = ("B1", "B2", "B3", "B4")
DEFAULT_BLUETOOTH_LIMIT = 7      # what the TP-Link UB500 Plus is advertised for; test cap measures the real one


def harness_buttons() -> dict[str, str]:
    """B1..B4 -> address from the PawPrint test harness's assignment, if it was run."""
    try:
        data = json.loads((config_directory() / "pawprint_tests" / "buttons.json").read_text(encoding="utf-8"))
        return {k: str(v).upper() for k, v in data.items() if isinstance(v, str)}
    except (OSError, ValueError):
        return {}


def discover(hub) -> dict:
    """Everything a session could use, as the bridge knows it right now."""
    buttons, civets, outputs = [], [], []
    names_used: dict[str, int] = {}

    def name_for(base: str, channel: str | None) -> str:
        names_used[base] = names_used.get(base, 0) + (0 if channel not in (None, "A") else 1)
        index = names_used[base]
        stem = base if index <= 1 else f"{base}{index}"
        return f"{stem}-{channel.lower()}" if channel else stem

    for address, device in sorted(hub.ble_manager.devices.items(), key=lambda kv: kv[1].label):
        connected = hub.dg_status.get(address) == "Connected"
        if device.kind == PAWPRINT:
            options = hub.settings.pawprint.get(address, {})
            buttons.append({"id": sensor_id(address), "address": address, "name": device.label,
                            "connected": connected, "color": options.get("color")})
        elif device.kind == CIVET:
            civets.append({"id": sensor_id(address, "civet"), "name": device.label, "connected": connected})
        elif device.kind in COYOTES or device.kind == OPOSSUM:
            base = "vibe" if device.kind == OPOSSUM else "estim"
            for channel in ("A", "B"):
                outputs.append({"id": dglab_output(address, channel).public, "device": device.label,
                                "kind": device.kind, "channel": channel, "connected": connected,
                                "name": name_for(base, channel), "role": "level",
                                "ceiling": DEFAULT_CEILING[base], "use": True})
    broker = bool(hub.service and hub.service.broker and hub.service.broker.connected)
    for device in hub.settings.devices:
        for mode, base, role, use in (("shock", "shock", "pulse", True), ("vibration", "buzz", "level", False)):
            outputs.append({"id": pishock_output(device.uid, mode).public, "device": device.name,
                            "kind": f"PiShock {mode}", "channel": mode, "connected": broker,
                            "name": name_for(base, None), "role": role, "ceiling": DEFAULT_CEILING[base],
                            "use": use})
    return {"buttons": buttons, "civets": civets, "outputs": outputs}


def auto_fill(saved: dict | None, found: dict, hints: dict[str, str] | None = None) -> dict:
    """Session settings with every gap filled from what was found. Saved choices win while their device
    is still known; nothing already chosen is changed."""
    session = dict(saved or {})
    hints = harness_buttons() if hints is None else hints
    known_buttons = {b["id"].lower(): b for b in found["buttons"]}
    by_address = {b["address"].upper(): b["id"] for b in found["buttons"]}
    by_color = {}
    for b in found["buttons"]:
        if b.get("color") in range(1, 7) and b["color"] not in by_color:
            by_color[b["color"]] = b["id"]
    chosen = {k: v for k, v in dict(session.get("buttons") or {}).items()
              if k in LABELS and v and v.lower() in known_buttons}
    taken = {v.lower() for v in chosen.values()}
    for label in LABELS:
        if chosen.get(label):
            continue
        guess = by_address.get(hints.get(label, "").upper()) or by_color.get(int(label[1:]))
        if guess and guess.lower() not in taken:
            taken.add(guess.lower())
            chosen[label] = guess
    session["buttons"] = chosen
    session["beacon"] = ""            # there are four buttons, none of them a light (older settings had a B6)
    civet_ids = [c["id"] for c in found["civets"]]
    if session.get("civet") not in civet_ids:
        session["civet"] = civet_ids[0] if civet_ids else ""
    saved_outputs = {o["id"]: o for o in session.get("outputs", [])}
    merged = []
    for output in found["outputs"]:
        previous = saved_outputs.get(output["id"])
        entry = {k: output[k] for k in ("id", "name", "role", "ceiling", "use")}
        if previous:
            entry.update({k: previous[k] for k in ("name", "role", "ceiling", "use") if k in previous})
        merged.append(entry)
    # keep saved outputs whose device is not around right now (e.g. a Coyote switched off), unused
    for output_id, previous in saved_outputs.items():
        if output_id not in {o["id"] for o in merged}:
            merged.append({**previous, "missing": True})
    session["outputs"] = merged
    return session


def bluetooth_devices(session: dict, found: dict) -> list[str]:
    """Names of the Bluetooth devices this session uses: the assigned buttons, the civet, and every DG-LAB
    device with an output in use. PiShock goes over Wi-Fi and doesn't count."""
    names = []
    buttons = {b["id"].lower(): b for b in found["buttons"]}
    for label in LABELS:
        sensor = (session.get("buttons") or {}).get(label, "")
        if sensor:
            button = buttons.get(sensor.lower())
            names.append(f"{label} ({button['name']})" if button else label)
    civet = next((c for c in found["civets"] if c["id"] == session.get("civet")), None)
    if civet:
        names.append(civet["name"])
    devices = {o["id"]: o["device"] for o in found["outputs"] if o["id"].startswith("dglab:")}
    for output in session.get("outputs", []):
        device = devices.get(output["id"])
        if output.get("use") and not output.get("missing") and device and device not in names:
            names.append(device)
    return names


def bluetooth_order(session: dict) -> list[tuple[str, str]]:
    """(address, role) of every Bluetooth device the session uses, in the order to connect them: B1 first, so
    the stop is there before anything else, then B2, then the DG-LAB outputs, then the other sensors."""
    def address_of(sid: str, parts: int = 6) -> str:
        bits = sid.split(":")[1:1 + parts]
        return ":".join(bits).upper() if len(bits) == parts else ""
    order: list[tuple[str, str]] = []
    seen = set()

    def add(address: str, role: str):
        if address and address not in seen:
            seen.add(address)
            order.append((address, role))
    buttons = session.get("buttons") or {}
    for label in ("B1", "B2"):
        add(address_of(buttons.get(label, "")), label)
    for output in session.get("outputs", []):
        if output.get("use") and str(output.get("id", "")).startswith("dglab:"):
            add(address_of(output["id"]), output.get("name") or "output")
    for label in LABELS:
        if label not in ("B1", "B2"):
            add(address_of(buttons.get(label, "")), label)
    if session.get("civet"):
        add(address_of(session["civet"]), "civet")
    return order


def bluetooth_limit(session: dict) -> int:
    try:
        return max(1, int(session.get("bluetooth_limit", DEFAULT_BLUETOOTH_LIMIT)))
    except (TypeError, ValueError):
        return DEFAULT_BLUETOOTH_LIMIT


def bluetooth_row(session: dict, found: dict) -> tuple[str, bool, str]:
    """A warning, not a block: over the limit, some devices won't connect, and which to leave out is yours."""
    names, limit = bluetooth_devices(session, found), bluetooth_limit(session)
    if len(names) <= limit:
        return ("Bluetooth", True, f"{len(names)} of {limit} devices: {', '.join(names) or 'none'}")
    return ("Bluetooth", False, f"{len(names)} devices but the adapter holds {limit}: leave {len(names) - limit} "
                                f"out (a button or the civet set to —, or every output of a device unticked). "
                                f"Now: {', '.join(names)}")


def checklist(session: dict, found: dict, audio_status: dict, model_ready: bool) -> list[tuple[str, bool, str]]:
    """(item, ok, detail) rows for the Session page. B1, B2 and the Master are required."""
    buttons = {b["id"].lower(): b for b in found["buttons"]}
    rows = []
    for label, what in (("B1", "stop"), ("B2", "response / check-in"), ("B3", "pull"), ("B4", "pull")):
        sensor = (session.get("buttons") or {}).get(label, "")
        button = buttons.get(sensor.lower()) if sensor else None
        ok = bool(button and button["connected"])
        detail = (f"{button['name']} — {'connected' if button['connected'] else 'not connected'}" if button
                  else "not assigned")
        rows.append((f"{label} ({what})", ok if label in ("B1", "B2") else (ok or not sensor), detail))
    civet = next((c for c in found["civets"] if c["id"] == session.get("civet")), None)
    rows.append(("Civet (edge cuts)", True, f"{civet['name']} — {'connected' if civet['connected'] else 'not connected'}"
                 if civet else "none"))
    used = [o for o in session.get("outputs", []) if o.get("use") and not o.get("missing")]
    status = {o["id"]: o for o in found["outputs"]}
    for output in used:
        live = status.get(output["id"], {})
        rows.append((f"Output {output['name']}", bool(live.get("connected")),
                     f"{live.get('device', '?')} {live.get('channel', '')} · {output['role']} · ceiling "
                     f"{output['ceiling']} %" + ("" if live.get("connected") else " — not connected")))
    if not used:
        rows.append(("Outputs", False, "none chosen"))
    rows.append(bluetooth_row(session, found))
    rows.append(("Voice", bool(audio_status.get("tts")), audio_status.get("detail") or "off"))
    rows.append(("Microphone", True, "on" if audio_status.get("mic") else "off (no dictation, no spoken safeword)"))
    rows.append(("Master (Open WebUI)", model_ready, "ready" if model_ready
                 else "set the URL, API key and model on the Settings page"))
    return rows
