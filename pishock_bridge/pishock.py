"""PiShock documented V2 broker transport; no serial or Wi-Fi manipulation."""
from __future__ import annotations
import asyncio
import json
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from typing import Callable, Awaitable
import websockets
from . import __version__
from .models import Shocker

BROKER = "wss://broker.pishock.com/v2"
AUTH = "https://auth.pishock.com/Auth/GetUserIfAPIKeyValid"
# The legacy ps.pishock.com endpoint may no longer work (2026).
DEVICES_URLS = [
    "https://api.pishock.com/PiShock/GetUserDevices",
    "https://ps.pishock.com/PiShock/GetUserDevices",
]


class PiShockRequestError(RuntimeError):
    """A safe-to-display HTTP diagnostic that never embeds credentials or URLs."""


def _http_error_detail(exc: Exception) -> str:
    """Never use str(exc): urllib HTTP exceptions can print secret-filled URLs."""
    if isinstance(exc, HTTPError):
        return f"HTTP {exc.code} returned by PiShock"
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return "network timeout or connection failure"
    if isinstance(exc, URLError):
        reason = exc.reason
        if isinstance(reason, (TimeoutError, ConnectionError)):
            return "network timeout or connection failure"
        return f"network error ({type(reason).__name__})"
    if isinstance(exc, ssl.SSLError):
        return "TLS certificate or handshake error"
    if isinstance(exc, json.JSONDecodeError):
        return "server returned invalid JSON"
    return f"unexpected response ({type(exc).__name__})"


def _json_get(base: str, query: dict, api_key: str) -> object:
    # PiShock changed its HTTP authentication in September 2026. Do not put
    # API keys in URLs (which can be logged by proxies and HTTP libraries).
    url = base + "?" + urlencode(query)
    req = Request(url, headers={
        "Accept": "application/json",
        "User-Agent": f"PiShock-Intiface-Bridge/{__version__}",
        "X-PiShock-Api-Key": api_key,
    })
    with urlopen(req, timeout=8, context=ssl.create_default_context()) as r:
        return json.loads(r.read(1_000_000).decode("utf-8"))


def discover_devices(user_id: int, api_key: str) -> list[Shocker]:
    failures: list[str] = []
    for base in DEVICES_URLS:
        try:
            result = _json_get(base, {"UserId": user_id, "api": "true"}, api_key)
            if not isinstance(result, list):
                raise PiShockRequestError("device discovery returned unexpected JSON shape")
            devices: list[Shocker] = []
            for hub in result:
                for shocker in hub.get("shockers", []):
                    devices.append(Shocker.from_dict({
                        "client_id": hub["clientId"], "shocker_id": shocker["shockerId"],
                        "name": shocker.get("name", "Shocker"),
                        "hub_name": hub.get("name", "PiShock"),
                        "paused": shocker.get("isPaused", False),
                    }))
            return devices
        except PiShockRequestError as exc:
            failures.append(f"{base.split('/')[2]}: {exc}")
        except Exception as exc:
            failures.append(f"{base.split('/')[2]}: {_http_error_detail(exc)}")
    raise PiShockRequestError("; ".join(failures))


def resolve_user_id(username: str, api_key: str) -> int:
    try:
        result = _json_get(AUTH, {"username": username}, api_key)
    except Exception as exc:
        raise PiShockRequestError(f"User ID lookup: {_http_error_detail(exc)}") from None
    if not isinstance(result, dict):
        raise PiShockRequestError("User ID lookup: unexpected JSON response")
    value = result.get("UserID", result.get("UserId", result.get("userId")))
    try:
        uid = int(value)
    except (TypeError, ValueError):
        raise PiShockRequestError("User ID lookup: server did not return a valid UserID") from None
    if uid <= 0:
        raise PiShockRequestError("User ID lookup: server returned invalid UserID")
    return uid


class Broker:
    def __init__(self, username: str, api_key: str, user_id: int, emit: Callable[[str, str], None]):
        self.username, self._key, self.user_id = username, api_key, user_id
        self.emit = emit
        self.connected = False
        self.ws = None
        self._send_lock = asyncio.Lock()
        self._ping_future: asyncio.Future | None = None
        self._publish_future: asyncio.Future | None = None
        self._publish_expected: tuple | None = None
        self._publish_lock = asyncio.Lock()
        self._stop = False
        self.on_connection: Callable[[bool], Awaitable[None]] | None = None
        # Reconnect delay grows on repeated failures so an offline PC or a
        # rejected key does not hammer the PiShock cloud every few seconds.
        self.retry_initial = 4.0
        self.retry_max = 30.0

    @staticmethod
    def make_command(user_id: int, shocker: Shocker, mode: str, intensity: int, duration_ms: int) -> dict:
        code = {"vibration": "v", "beep": "b", "shock": "s", "stop": "e"}[mode]
        return {"Operation": "PUBLISH", "PublishCommands": [{
            "Target": f"c{shocker.client_id}-ops",
            "Body": {"id": shocker.shocker_id, "m": code,
                     "i": int(intensity), "d": int(duration_ms), "r": True,
                     "l": {"u": user_id, "ty": "api", "w": False,
                           "h": False, "o": "PiShock-Intiface-Bridge"}}
        }]}

    async def run(self) -> None:
        self._stop = False
        delay = self.retry_initial
        # Do not automatically reconnect and re-arm anything on reconnect.
        while not self._stop:
            was_online = False
            try:
                q = urlencode({"Username": self.username, "ApiKey": self._key})
                async with websockets.connect(BROKER + "?" + q, open_timeout=8,
                                              ping_interval=20, ping_timeout=10,
                                              max_size=1_000_000) as ws:
                    self.ws = ws
                    self._ping_future = asyncio.get_running_loop().create_future()
                    await ws.send(json.dumps({"Operation": "PING"}))
                    listener = asyncio.create_task(self._receive(ws))
                    try:
                        await asyncio.wait_for(self._ping_future, timeout=8)
                        self.connected = True
                        was_online = True
                        delay = self.retry_initial
                        self.emit("broker", "Connected")
                        self.emit("log", "PiShock broker connected (PONG received)")
                        if self.on_connection:
                            await self.on_connection(True)
                        await listener
                    finally:
                        listener.cancel()
                        await asyncio.gather(listener, return_exceptions=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Never log raw exceptions: the WebSocket URL contains the API key.
                self.emit("log", f"PiShock WebSocket connection failed: {self.describe_failure(exc)}; "
                                 f"retry in {delay:g} seconds")
            finally:
                self.connected = False
                self.ws = None
                if self._publish_future and not self._publish_future.done():
                    self._publish_future.set_exception(ConnectionError("broker disconnected"))
                # Only an established session can be "lost". Repeated failed
                # attempts must not re-run teardown (and log it) every retry.
                if was_online and self.on_connection:
                    await self.on_connection(False)
            if not self._stop:
                self.emit("broker", f"Reconnecting in {delay:g}s" if not was_online else "Reconnecting")
                await asyncio.sleep(delay if not was_online else self.retry_initial)
                if not was_online:
                    delay = min(self.retry_max, delay * 2)
        self.emit("broker", "Disconnected")

    @staticmethod
    def describe_failure(exc: BaseException) -> str:
        """Credential-free one-line reason for a failed broker connection."""
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", getattr(response, "status", None))
        if isinstance(status, int):
            if status in (401, 403):
                return f"HTTP {status} (check PiShock username and API key)"
            return f"HTTP {status}"
        if isinstance(exc, TimeoutError):
            return "timeout"
        if isinstance(exc, OSError):
            return f"network error ({type(exc).__name__})"
        return type(exc).__name__

    @staticmethod
    def _command_identity(payload: object) -> tuple | None:
        """Identify the exact target/mode/strength/duration acknowledged by the broker.

        An uncorrelated acknowledgement (especially a delayed STOP acknowledgement)
        must never be credited to the next command on this connection.
        """
        try:
            if isinstance(payload, str):
                payload = json.loads(payload)
            if not isinstance(payload, dict) or payload.get("Operation") != "PUBLISH":
                return None
            operation, = payload["PublishCommands"]
            body = operation["Body"]
            return (str(operation["Target"]), str(body["id"]),
                    str(body["m"]), int(body["i"]), int(body["d"]))
        except (KeyError, IndexError, TypeError, ValueError):
            return None

    async def _receive(self, ws) -> None:
        async for raw in ws:
            try:
                data = json.loads(raw)
            except (ValueError, TypeError):
                continue
            if not isinstance(data, dict):
                continue
            original_id = self._command_identity(data.get("OriginalCommand"))
            is_current = original_id is not None and original_id == self._publish_expected
            if data.get("IsError") is True:
                # Never log server-controlled error bodies or the original request.
                self.emit("log", "PiShock broker returned an error (check permissions/IDs)")
                if is_current and self._publish_future and not self._publish_future.done():
                    self._publish_future.set_exception(RuntimeError("Broker rejected command"))
                continue
            if data.get("Message") == "PONG" and self._ping_future and not self._ping_future.done():
                self._ping_future.set_result(True)
            if data.get("Message") == "Publish successful." and is_current and self._publish_future and not self._publish_future.done():
                self._publish_future.set_result(True)

    async def publish(self, shocker: Shocker, mode: str, intensity: int, duration_ms: int) -> None:
        """One attempt only. Broker ACK is *not* a hardware delivery guarantee."""
        if not self.connected or self.ws is None:
            raise ConnectionError("PiShock broker disconnected")
        async with self._publish_lock:
            future = asyncio.get_running_loop().create_future()
            self._publish_future = future
            payload = self.make_command(self.user_id, shocker, mode, intensity, duration_ms)
            self._publish_expected = self._command_identity(payload)
            try:
                async with self._send_lock:
                    await self.ws.send(json.dumps(payload, separators=(",", ":")))
                await asyncio.wait_for(future, timeout=3)
            finally:
                self._publish_future = None
                self._publish_expected = None

    async def send_stop(self, shocker: Shocker) -> bool:
        """Best effort, bypass publish ACK queue. False means not dispatched."""
        ws = self.ws
        if not self.connected or ws is None:
            return False
        try:
            payload = self.make_command(self.user_id, shocker, "stop", 0, 0)
            async with self._send_lock:
                await asyncio.wait_for(ws.send(json.dumps(payload, separators=(",", ":"))), timeout=1)
            self.emit("log", f"PiShock STOP (m=e) dispatched for {shocker.uid} — hardware receipt unconfirmed")
            return True
        except Exception:
            return False

    def request_shutdown(self) -> None:
        self._stop = True
