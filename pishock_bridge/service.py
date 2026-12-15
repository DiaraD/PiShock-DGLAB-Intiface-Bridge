"""Asyncio service hosted on a daemon worker, providing thread-safe GUI calls."""
from __future__ import annotations
import asyncio
import queue
import threading
import traceback
from .models import Settings, Shocker
from .pishock import Broker, PiShockRequestError, discover_devices, resolve_user_id
from .controller import Controller, describe_publish_error
from .intiface import VirtualDeviceManager
from .mixer import LevelMixer


class BridgeStartupError(RuntimeError):
    """A safe error message suitable for displaying and logging."""


class BridgeService:
    def __init__(self, settings: Settings, api_key: str, events: queue.Queue | None = None):
        self.settings = settings
        self.api_key = api_key
        self.events: queue.Queue[tuple[str, str]] = events if events is not None else queue.Queue()
        self.mixer: LevelMixer | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.thread: threading.Thread | None = None
        self.broker: Broker | None = None
        self.controller: Controller | None = None
        self.manager: VirtualDeviceManager | None = None
        self.main_task: asyncio.Task | None = None
        self.started = threading.Event()

    def emit(self, name: str, message: str) -> None:
        self.events.put((name, message))

    async def _run(self):
        try:
            self.settings.validate()
        except ValueError as exc:
            raise BridgeStartupError(str(exc)) from None
        if not self.settings.username.strip() or not self.api_key.strip():
            raise BridgeStartupError("Enter PiShock username and API key")
        self.emit("broker", "Authenticating")
        if not self.settings.user_id:
            self.emit("log", "PiShock authentication: looking up User ID using HTTP header")
            try:
                self.settings.user_id = await asyncio.to_thread(
                    resolve_user_id, self.settings.username, self.api_key)
            except PiShockRequestError as exc:
                raise BridgeStartupError(str(exc)) from None
            self.emit("log", "User ID lookup succeeded")
            self.emit("userid", str(self.settings.user_id))
        else:
            self.emit("log", "Using configured User ID (skipping HTTP User ID lookup)")
        try:
            self.emit("log", "Discovering PiShock devices (HTTP)...")
            remote = await asyncio.to_thread(discover_devices, self.settings.user_id, self.api_key)
            existing = {d.uid: d for d in self.settings.devices}
            existing.update({d.uid: d for d in remote})
            self.settings.devices = list(existing.values())
            self.emit("devices", str(len(self.settings.devices)))
        except PiShockRequestError as exc:
            self.emit("log", f"Cloud discovery unavailable ({exc}); using configured manual devices")
        except Exception as exc:
            self.emit("log", f"Cloud discovery unavailable ({type(exc).__name__}); using configured manual devices")
        self.emit("log", "PiShock HTTP stage complete; connecting to V2 WebSocket broker")
        self.broker = Broker(self.settings.username, self.api_key, self.settings.user_id, self.emit)
        self.controller = Controller(self.settings, self.broker, self.emit)
        self.mixer = LevelMixer(self._forward)
        self.manager = VirtualDeviceManager(
            self.settings, self.controller, self.emit,
            submit=lambda device, mode, level: self.mixer.set((device.uid, mode), "intiface", level),
            on_end=lambda device, mode: self.mixer.drop((device.uid, mode), "intiface"))

        async def connection_change(online: bool):
            if online:
                await self.manager.start()
            else:
                await self.manager.stop()
                await self.controller.broker_lost()

        self.broker.on_connection = connection_change
        await self.broker.run()

    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self.started.clear()

        def run_thread():
            self.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self.loop)
            self.started.set()
            self.main_task = self.loop.create_task(self._run())
            try:
                self.loop.run_until_complete(self.main_task)
            except asyncio.CancelledError:
                pass
            except BridgeStartupError as exc:
                self.emit("error", f"Connection failed: {exc}")
                self.emit("broker", "Disconnected")
            except Exception as exc:
                # Local source location is useful for a bug report; no URLs or tokens.
                frames = traceback.extract_tb(exc.__traceback__)
                where = f"{frames[-1].filename.rsplit('/', 1)[-1].rsplit(chr(92), 1)[-1]}:{frames[-1].lineno}" if frames else "unknown"
                self.emit("error", f"Internal bridge error ({type(exc).__name__}) at {where}")
                self.emit("broker", "Disconnected")
            finally:
                if self.manager:
                    self.loop.run_until_complete(self.manager.stop())
                pending = asyncio.all_tasks(self.loop)
                for t in pending:
                    t.cancel()
                self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                self.loop.close()
                self.loop = None

        self.thread = threading.Thread(target=run_thread, daemon=True, name="PiShockBridgeWorker")
        self.thread.start()
        self.started.wait(timeout=2)

    def dispatch(self, coroutine, label: str | None = None):
        if not self.loop or not self.thread or not self.thread.is_alive():
            coroutine.close()
            return None
        future = asyncio.run_coroutine_threadsafe(coroutine, self.loop)
        if label:
            def report(done):
                if done.cancelled():
                    return
                exc = done.exception()
                if exc is not None:
                    self.emit("log", f"{label} failed: {describe_publish_error(exc)}")
            future.add_done_callback(report)
        return future

    @property
    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    async def _shutdown(self):
        if self.manager:
            await self.manager.stop()
        if self.controller:
            await self.controller.shutdown_stop()
        if self.broker:
            self.broker.request_shutdown()
            if self.broker.ws:
                await self.broker.ws.close()

    def stop(self) -> None:
        if not self.loop or not self.thread or not self.thread.is_alive():
            return
        future = self.dispatch(self._shutdown(), "Shutdown")
        if future:
            try:
                future.result(timeout=4)
            except Exception:
                pass
        if self.main_task and not self.main_task.done() and self.loop:
            self.loop.call_soon_threadsafe(self.main_task.cancel)
        self.thread.join(timeout=2)

    async def _update(self) -> None:
        if not self.controller or not self.manager:
            return
        # Disabled mode cancels future queued updates; no implicit cloud stop.
        for d in self.settings.devices:
            for mode in ("vibration", "beep", "shock"):
                if not self.controller.allowed(d.uid, mode):
                    await self.controller.disable(d, mode)
        await self.manager.reconcile()

    async def _forward(self, target, level: int) -> None:
        uid, mode = target
        shocker = next((d for d in self.settings.devices if d.uid == uid), None)
        if shocker is not None:
            await self.controller.command(shocker, mode, level)

    def shocker(self, uid: str) -> Shocker | None:
        return next((d for d in self.settings.devices if d.uid == uid), None)

    # ---- thread-safe entry points for the hub (API, OSC, scenes) ----------
    def set_level(self, uid: str, mode: str, source: str, level: int):
        """Feed a 0..20 level from ``source`` through the mixer (like Intiface)."""
        if not self.mixer:
            return None
        return self.dispatch(self.mixer.set((uid, mode), source, level), f"{mode} level")

    def release_source(self, source: str):
        if not self.mixer:
            return None
        return self.dispatch(self.mixer.release_source(source), "Release")

    def stop_pishock(self, uid: str | None = None, reason: str = "stop"):
        """STOP one shocker, or all. Concurrent future with {uid: sent}, or None if not running."""
        if not self.controller:
            return None
        if uid is None:
            return self.dispatch(self.controller.stop_all(reason))
        shocker = self.shocker(uid)
        if shocker is None:
            return None

        async def one():
            return {uid: await self.controller.stop(shocker, reason)}
        return self.dispatch(one())

    def pulse(self, uid: str, mode: str, intensity: int, duration_ms: int):
        """Returns a concurrent future with (sent, text), or None if not connected."""
        shocker = self.shocker(uid)
        if not self.controller or shocker is None:
            return None
        return self.dispatch(self.controller.pulse(shocker, mode, intensity, duration_ms))

    def update_settings(self) -> None:
        if self.loop and self.manager:
            self.dispatch(self._update(), "Settings update")

    def test_selected_beep(self, uid: str) -> None:
        if not self.controller or not self.broker or not self.broker.connected:
            self.emit("log", "Test beep unavailable: PiShock broker disconnected")
            return
        shocker = next((d for d in self.settings.devices if d.uid == uid), None)
        if shocker is None:
            self.emit("log", "Test beep unavailable: selected device no longer configured")
            return
        self.dispatch(self.controller.test_beep(shocker), "Test beep")

    def test_selected_vibration(self, uid: str) -> None:
        if not self.controller or not self.broker or not self.broker.connected:
            self.emit("log", "Test vibration unavailable: PiShock broker disconnected")
            return
        shocker = next((d for d in self.settings.devices if d.uid == uid), None)
        if shocker is None:
            self.emit("log", "Test vibration unavailable: selected ID unknown")
            return
        self.dispatch(self.controller.test_vibration(shocker), "Test vibration")

