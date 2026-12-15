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
from .session_guard import GuardState, SessionGuard, default_guard


class BridgeStartupError(RuntimeError):
    """A safe error message suitable for displaying and logging."""


class BridgeService:
    def __init__(self, settings: Settings, api_key: str, guard: SessionGuard | None = None):
        self.guard = guard if guard is not None else default_guard()
        self.settings = settings
        self.api_key = api_key
        self.events: queue.Queue[tuple[str, str]] = queue.Queue()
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
        self.controller = Controller(self.settings, self.broker, self.emit, guard=self.guard)
        self.manager = VirtualDeviceManager(self.settings, self.controller, self.emit, guard=self.guard)

        async def connection_change(online: bool):
            if online:
                await self.manager.start()
            else:
                await self.manager.stop()
                await self.controller.broker_lost()

        self.broker.on_connection = connection_change
        await self.broker.run()

    def _guard_changed(self, old: GuardState, new: GuardState, reason: str) -> None:
        """Runs on the caller's thread: hand the work to this service's loop."""
        self.dispatch(self._apply_guard(old, new, reason), "Session guard")

    async def _apply_guard(self, old: GuardState, new: GuardState, reason: str) -> None:
        if self.controller is not None:
            unlocking = old is GuardState.IDLE and new is GuardState.IDLE
            resuming = new is GuardState.RUNNING and old is not GuardState.IDLE
            # STOP on pause, stop (also repeated) and end; and on begin, so a
            # session never starts on top of an Intiface-driven pulse.
            if not unlocking and not resuming:
                await self.controller.session_stop(f"{new.value} ({reason})")
        if self.manager is not None:
            await self.manager.reconcile()

    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self.guard.add_listener(self._guard_changed)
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
        self.guard.remove_listener(self._guard_changed)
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
                if not self.settings.is_enabled(d.uid, mode):
                    await self.controller.disable(d, mode)
        await self.manager.reconcile()

    def update_settings(self) -> None:
        if self.loop and self.manager:
            self.dispatch(self._update(), "Settings update")

    def session_pulse(self, uid: str, percent: int):
        """Console thigh pulse (thread-safe). The guard and harness status decide
        whether it is sent; returns the concurrent future, or None if not running."""
        if not self.controller:
            return None
        shocker = next((d for d in self.settings.devices if d.uid == uid), None)
        if shocker is None:
            self.emit("log", "Session pulse unavailable: unknown shocker")
            return None
        return self.dispatch(self.controller.session_pulse(shocker, percent), "Session pulse")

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

