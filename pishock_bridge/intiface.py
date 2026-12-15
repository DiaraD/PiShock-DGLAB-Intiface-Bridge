"""Intiface hardware-facing WebSocket Device Manager emulation.

Each PiShock can appear as three Lovense Hush *compatible* virtual devices.
The connection handshake is not a registration acknowledgement: Intiface must
also send a DeviceType query and recognise the reply via its device config.
"""
from __future__ import annotations
import asyncio
import hashlib
import json
import re
import websockets
from websockets.exceptions import ConnectionClosed
from .models import MODES, Settings, Shocker, LOVENSE_MODELS
from .controller import describe_publish_error

# These models all support single-channel Vibrate:N (0..20). Intiface uses
# the model letter to show three different names, avoiding six identical Hush
# entries. This is an Intiface compatibility trick, not a real Lovense toy.
MODE_MODELS = {"vibration": ("Z", "Lovense Hush"),
               "beep": ("S", "Lovense Lush"),
               "shock": ("W", "Lovense Domi")}


def model_key(shocker: Shocker, mode: str) -> str:
    """Settings key for this virtual device's "Shows as" model."""
    return f"{shocker.uid}:{mode}"


def model_for(settings: Settings, shocker: Shocker, mode: str) -> str:
    return settings.model_letter(model_key(shocker, mode), MODE_MODELS[mode][0])


def virtual_address(shocker: Shocker, mode: str) -> str:
    return hashlib.sha256(f"pishock-intiface-v1:{shocker.uid}:{mode}".encode()).hexdigest()[:12].upper()


def decode_lovense_command(payload: bytes | str, address: str, mode: str = "vibration", model: str | None = None) -> tuple[bytes | str | None, list[int]]:
    """Return (wire response, levels) for commands in a Lovense byte message.

    DeviceType follows the authoritative Lovense definition model:firmware:MAC.
    Some old WSDM examples reverse the last two fields; we intentionally use
    the real protocol order from https://buttplug.io/stpihkal/protocols/lovense/.
    """
    if mode not in MODE_MODELS:
        return None, []
    if not isinstance(payload, (str, bytes)) or len(payload) > 4096:
        return None, []
    binary = isinstance(payload, bytes)
    try:
        raw = payload.decode("ascii") if binary else payload
    except UnicodeDecodeError:
        return None, []
    levels: list[int] = []
    replies: list[str] = []
    for item in raw.replace("\n", ";").split(";"):
        item = item.strip()
        if not item:
            continue
        if item == "DeviceType":
            replies.append(f"{model or MODE_MODELS[mode][0]}:11:{address};")
        elif item == "Battery":
            # Synthetic value only; battery telemetry unavailable via bridge.
            replies.append("100;")
        elif item.startswith("Status:"):
            replies.append("2;")
        elif item in {"PowerOff", "StopDevice"}:
            levels.append(0)
            replies.append("OK;")
        elif item.startswith("AutoSwitch:"):
            replies.append("OK;")
        elif (match := re.fullmatch(r"Vibrate(?:1|2)?:(\d{1,2})", item)):
            n = int(match.group(1))
            if 0 <= n <= 20:
                levels.append(n)
                replies.append("OK;")
        else:
            # Never interpret unknown bytes as physical output commands.
            replies.append("ERR;")
    reply = "".join(replies)
    return (reply.encode("ascii") if binary else reply), levels


def _has_command(payload: bytes | str, command: str) -> bool:
    if not isinstance(payload, (str, bytes)):
        return False
    try:
        raw = payload.decode("ascii") if isinstance(payload, bytes) else payload
    except UnicodeDecodeError:
        return False
    return command in (part.strip() for part in raw.replace("\n", ";").split(";"))


def close_diagnostic(code: int | None, initialized: bool) -> str:
    """Constant, credential-free advice; never echo peer-controlled reason text."""
    prefix = f"Intiface WebSocket closed (code {code if code is not None else 'unknown'})."
    if not initialized:
        return prefix + " No DeviceType query received. Check Device WebSocket Server, lovense protocol, and exact websocket name LVSDevice in Intiface."
    if code in (1000, 1001):
        return prefix + " Intiface ended session normally; check its Devices panel and engine log."
    return prefix + " DeviceType was answered, but Intiface ended the session; inspect its engine log."


async def probe_intiface(url: str) -> str:
    """Test Intiface device registration without credentials or PiShock commands.

    Creates one temporary *nonphysical* Lovense-compatible websocket device.
    It never forwards any control commands and disconnects after a few seconds.
    """
    import secrets
    address = secrets.token_hex(6).upper()
    try:
        async with websockets.connect(url, open_timeout=4, ping_interval=None,
                                      max_size=8192) as ws:
            await ws.send(json.dumps({"identifier": "LVSDevice", "address": address, "version": 0}))
            try:
                packet = await asyncio.wait_for(ws.recv(), 5)
            except asyncio.TimeoutError:
                return ("TCP/WebSocket connection works, but Intiface sent no DeviceType within 5s. "
                        "Confirm lovense + exact name LVSDevice is configured and the engine is running.")
            except ConnectionClosed as exc:
                return "Rejected before initialization: " + close_diagnostic(
                    exc.rcvd.code if exc.rcvd else None, False)
            if not _has_command(packet, "DeviceType"):
                return ("WebSocket connected, but first request was not DeviceType. "
                        "Review Intiface device config and engine log.")
            response, _ = decode_lovense_command(packet, address)
            if response:
                await ws.send(response if isinstance(response, bytes) else response.encode("ascii"))
            # Recognizing DeviceType is a positive sign, but not final registration.
            # Answer other harmless initialization queries briefly, never forward output.
            for _ in range(3):
                try:
                    packet = await asyncio.wait_for(ws.recv(), 0.7)
                except asyncio.TimeoutError:
                    break
                except ConnectionClosed as exc:
                    return "DeviceType answered, but " + close_diagnostic(
                        exc.rcvd.code if exc.rcvd else None, True)
                response, _ = decode_lovense_command(packet, address)
                if response:
                    await ws.send(response if isinstance(response, bytes) else response.encode("ascii"))
            return ("DeviceType request received and answered successfully. "
                    "Look for a temporary Lovense Hush in Intiface Devices; "
                    "if absent, inspect the Intiface engine log for protocol/UDCF errors.")
    except OSError as exc:
        return (f"Cannot reach Intiface device WebSocket (errno={exc.errno}). "
                "Enable the Device WebSocket Server and verify port (usually 54817).")
    except ConnectionClosed as exc:
        return close_diagnostic(exc.rcvd.code if exc.rcvd else None, False)
    except Exception as exc:
        return f"Intiface probe failed: {type(exc).__name__}. Check engine log."


class VirtualDeviceManager:
    def __init__(self, settings: Settings, controller, emit, guard=None):
        self.settings, self.controller, self.emit = settings, controller, emit
        # Optional SessionGuard: during a session (and until exposure is
        # unlocked afterwards) no PiShock device is registered with Intiface.
        self.guard = guard
        self.tasks: dict[tuple[str, str], asyncio.Task] = {}
        self.connected: set[tuple[str, str]] = set()  # DeviceType answered, NOT confirmed registered
        self.session_models: dict[tuple[str, str], str] = {}
        self.running = False

    def _desired(self) -> dict[tuple[str, str], Shocker]:
        if self.guard is not None and self.guard.intiface_suppressed:
            return {}
        return {(d.uid, mode): d for d in self.settings.devices for mode in MODES
                if not d.paused and self.settings.is_enabled(d.uid, mode)}

    def _session_state(self, device: Shocker, mode: str, state: str) -> None:
        """Per virtual device: 'connecting', 'registered' or 'offline'."""
        self.emit("intiface-session", {"uid": device.uid, "mode": mode, "state": state})

    def _summary(self) -> str:
        n = len(self.connected)
        return f"{n} device{'s' if n != 1 else ''} registered" if n else "Waiting for Intiface"

    async def start(self) -> None:
        self.running = True
        await self.reconcile()

    async def stop(self) -> None:
        self.running = False
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.tasks.clear()
        self.connected.clear()
        self.emit("intiface", "Not connected")

    async def reconcile(self) -> None:
        desired = self._desired() if self.running else {}
        for key, task in list(self.tasks.items()):
            changed_model = (key in desired and key in self.session_models and
                             self.session_models[key] != model_for(self.settings, desired[key], key[1]))
            if key not in desired or changed_model:
                # A new "Shows as" model needs a fresh registration: Intiface
                # only asks DeviceType once per connection.
                task.cancel()
                self.tasks.pop(key, None)
                if changed_model:
                    await asyncio.gather(task, return_exceptions=True)
        for key, device in desired.items():
            if key not in self.tasks or self.tasks[key].done():
                self.tasks[key] = asyncio.create_task(self._session(device, key[1], key))

    async def _session(self, device: Shocker, mode: str, key: tuple[str, str]) -> None:
        address = virtual_address(device, mode)
        model = model_for(self.settings, device, mode)
        self.session_models[key] = model
        last_diagnostic: str | None = None
        last_logged = 0.0
        try:
            while (self.running and self.settings.is_enabled(device.uid, mode)
                   and not (self.guard is not None and self.guard.intiface_suppressed)):
                initialized = False
                control_seen = False
                last_input_audit = 0.0
                try:
                    self._session_state(device, mode, "connecting")
                    async with websockets.connect(self.settings.intiface_url, open_timeout=4,
                                                  ping_interval=15, ping_timeout=8,
                                                  max_size=8192) as ws:
                        await ws.send(json.dumps({"identifier": "LVSDevice", "address": address, "version": 0}))
                        self.emit("log", f"Intiface handshake sent: {device.name} / {mode} / address {address}; awaiting DeviceType")
                        async for payload in ws:
                            if _has_command(payload, "DeviceType"):
                                initialized = True
                            response, levels = decode_lovense_command(payload, address, mode, model)
                            if response:
                                # Lovense protocol replies use binary frames after JSON handshake.
                                await ws.send(response.encode("ascii") if isinstance(response, str) else response)
                            if initialized and key not in self.connected:
                                self.connected.add(key)
                                self.emit("intiface", self._summary())
                                self._session_state(device, mode, "registered")
                                self.emit("log", f"Intiface DeviceType answered: {device.name} / {mode} / {address}")
                            if levels and not control_seen:
                                control_seen = True
                                self.emit("log", f"Intiface control command received: {device.name} / {mode} (registered device likely)")
                            # Show first control sample and then one summary every
                            # 5s. Never log untrusted raw frames or credentials.
                            if levels:
                                now = asyncio.get_running_loop().time()
                                if now - last_input_audit >= 5:
                                    self.emit("log", f"INTIFACE INPUT: {device.name} / {mode}: "
                                                     f"level {levels[-1]}/20 received")
                                    last_input_audit = now
                            # Preserve the original single-intensity-command limit.
                            for level in levels[:1]:
                                try:
                                    await self.controller.command(device, mode, level)
                                except asyncio.CancelledError:
                                    raise
                                except Exception as exc:
                                    # A slow/failed PiShock ACK is a PiShock problem; it must not
                                    # tear down this Intiface device session. No retry, no STOP.
                                    reason = describe_publish_error(exc)
                                    self.emit("log", f"{device.name} / {mode}: PiShock command failed ({reason})")
                                    self.controller._report(device, mode, f"Failed: {reason}", ok=False)
                        diagnostic = close_diagnostic(ws.close_code, initialized)
                except asyncio.CancelledError:
                    raise
                except ConnectionClosed as exc:
                    diagnostic = close_diagnostic(exc.rcvd.code if exc.rcvd else None, initialized)
                except OSError as exc:
                    # errno is informative but cannot contain URL credentials.
                    diagnostic = f"Intiface transport failed: OSError (errno={exc.errno}). Verify device server address/port and engine running."
                except Exception as exc:
                    # Do not emit exception messages (might include peer text or secrets).
                    diagnostic = f"Intiface session error ({type(exc).__name__}); check Intiface engine log."
                finally:
                    self.connected.discard(key)
                    # Clear only local buffered input on disconnect. No PiShock STOP.
                    await self.controller.disable(device, mode)
                    state = self.controller._state(device)
                    state.last_level[mode] = 0
                    self.emit("intiface", self._summary())
                    self._session_state(device, mode, "offline")
                if self.running and self.settings.is_enabled(device.uid, mode):
                    now = asyncio.get_running_loop().time()
                    if diagnostic != last_diagnostic or now - last_logged > 30:
                        self.emit("log", f"{device.name} / {mode}: {diagnostic} Retrying in 3s.")
                        last_diagnostic, last_logged = diagnostic, now
                    await asyncio.sleep(3)
        except asyncio.CancelledError:
            pass
        finally:
            self.connected.discard(key)
            self._session_state(device, mode, "offline")
