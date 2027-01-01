"""The hub: owns devices, settings and live state, with or without a window.

Threads:
- main thread (Tk mainloop, or the headless runner) calls :meth:`Hub.pump`
  every ~100 ms. Settings are only *changed* there.
- PiShock service thread, one Bluetooth thread per DG-LAB device, and the
  external-control thread (API, OSC, scenes; see ``server.py``).

Control sources feed per-output mixers (highest level wins): ``intiface``,
``api:<n>``, ``osc`` and ``scene``. External sources may only drive outputs
the user allowed with "Allow external control"; Intiface keeps using "Expose".
Nothing here ever sends a PiShock STOP.
"""
from __future__ import annotations

import datetime as dt
import queue
import threading
import time
from collections import deque
from dataclasses import replace

from .. import __version__
from ..dglab_connection import DGMultiConnectionManager, RememberedDevice
from ..dglab_output import OutputOptions, COYOTES, OUTPUT_KINDS
from ..dglab_pawprint import PAWPRINT, cmd_light, COLORS
from ..dglab_civet import CIVET, cmd_zero
from ..civet_detect import (Calibration, CalibrationRun, Detector, DetectorSettings, LeakRun, PromptedTest,
                            SENSITIVITY, save_recording)
from ..dglab_patterns import ChannelProfile, replace_pattern
from ..dglab_virtual import VIRTUAL_MODELS
from ..models import MODES, MAX_DURATION_MS, Settings, config_directory, save_settings
from ..service import BridgeService
from .bus import EventBus
from .ids import OutputId, dglab_output, norm_address, parse_sensor, pishock_output, sensor_id


def append_log_file(message: str, source: str = 'app') -> None:
    """Append to bridge.log (rotated at 1 MB). Never pass credentials here."""
    try:
        path = config_directory() / 'bridge.log'
        path.parent.mkdir(exist_ok=True, parents=True)
        if path.exists() and path.stat().st_size > 1_000_000:
            path.replace(path.with_suffix('.old.log'))
        with path.open('a', encoding='utf-8') as handle:
            handle.write(f'[{dt.datetime.now():%Y-%m-%d %H:%M:%S}] [{source}] {message}\n')
    except OSError:
        pass


def percent_to_level(percent) -> int:
    """API/OSC/scene percent (0..100) → Intiface-style step 0..20 (5 % steps)."""
    value = float(percent)
    if value != value:  # NaN
        raise ValueError('Level must be a number')
    return max(0, min(20, round(value / 5)))


class Hub:
    def __init__(self, settings: Settings, *, dg_factory=DGMultiConnectionManager, service_factory=BridgeService,
                 settings_path=None):
        self.settings = settings
        self.settings_path = settings_path
        self.service_factory = service_factory
        self.bus = EventBus()
        self.lock = threading.RLock()
        self.dg_events: queue.Queue = queue.Queue()   # raw events from DG-LAB workers
        self._internal: queue.Queue = queue.Queue()
        remembered = []
        for item in settings.dglab_remembered_devices:
            try:
                remembered.append(RememberedDevice.parse(item))
            except (ValueError, KeyError, TypeError):
                pass
        self.ble_manager = dg_factory(self.dg_events, remembered, settings.dglab_auto_connect)
        if hasattr(self.ble_manager, 'set_manual'):
            self.ble_manager.set_manual(settings.dglab_manual)
        self.service: BridgeService | None = None
        self.stopping_thread: threading.Thread | None = None
        self.api_key = ''
        # live state (read by the UI and the API)
        self.pishock_text, self.pishock_kind = 'Not connected', 'off'
        self.shocker_sessions: dict[tuple[str, str], str] = {}
        self.shocker_activity: dict[tuple[str, str], tuple[str, bool, float]] = {}
        self.dg_status: dict[str, str] = {}
        self.dg_output_note: dict[str, str] = {}
        self.dg_frame: dict[str, dict] = {}
        self.dg_frame_time: dict[str, float] = {}
        self.dg_intiface: dict[tuple[str, str], str] = {}
        self.sensors: dict[str, dict] = {}
        # Temporary waveform choices from API/scenes/sessions: (address, channel) -> (source, build), where
        # build(saved profile) -> the profile to play. Built from the saved profile every time, so a change on the
        # Waveforms page (strength, frequency) applies at once, even while a temporary pattern plays.
        self.pattern_overrides: dict[tuple[str, str], tuple[str, object]] = {}
        self.server = None   # ExternalServer, created by start()
        # Civet: clench detection per sensor, and a running calibration / test per sensor
        self.civet_detectors: dict[str, Detector] = {}
        self.civet_runs: dict[str, tuple[str, object]] = {}      # address -> (kind, run)
        self.civet_results: dict[str, dict] = {}                 # address -> last test outcome
        self.save_error: str | None = None
        self.audio = None              # play.player.Player while play.enabled
        self.session = None            # session.runner.SessionRunner while a session runs
        self._session_watchdog = False
        self._session_published = 0.0
        self._session_permitted = False
        self.device_test = None              # the device test, getting ready or story that runs or ran last
        self._audio_config: dict | None = None
        self._audio_lock = threading.Lock()

    # ------------------------------------------------------------------ lifecycle
    def start(self):
        self.push()
        self.ble_manager.start()
        self.audio_sync()

    def ensure_server(self, force: bool = False):
        """Start the external-control thread when API/OSC is on (or a scene is played)."""
        with self.lock:
            if self.server is None and (force or self.settings.api_enabled or self.settings.osc_enabled
                                        or self.settings.http_enabled):
                from .server import ExternalServer
                self.server = ExternalServer(self)
                self.server.start()
            return self.server

    def play_scene(self, scene: dict):
        """Start a scene from the UI / headless runner → concurrent future of the status."""
        server = self.ensure_server(force=True)
        return server.call(server.player.play(scene))

    def stop_scene(self):
        if self.server is not None and self.server.player is not None:
            return self.server.call(self.server.player.stop('stopped'))
        return None

    def pishock_stop(self, output_text: str | None = None, reason: str = "stop"):
        """Send a PiShock STOP to one shocker (any of its outputs) or all. Returns a
        concurrent future with {uid: sent}. Never needs *Allow external control*:
        stopping is always allowed."""
        if not self.service or not self.service.mixer:
            raise ConnectionError('PiShock is not connected')
        uid = None
        if output_text:
            output = OutputId.parse(output_text)
            if output.family != 'pishock':
                raise ValueError('Only PiShock outputs take a STOP')
            uid = output.device
        future = self.service.stop_pishock(uid, reason)
        if future is None:
            raise ConnectionError('PiShock is not connected' if uid is None else 'Unknown shocker')
        return future

    def release_all_external(self):
        """Panic button: stop the session and the scene, drop every API/OSC/scene/session level, and send a
        PiShock STOP to every shocker (so a pulse already running is cut too)."""
        self.stop_device_test()                  # a test, the getting ready or a story too
        session = self.session
        if session is not None:
            try:
                session.hotkey("stop")
            except Exception:
                pass
        if self.service and self.service.mixer:
            try:
                self.pishock_stop(reason='Release all external')
            except (ConnectionError, ValueError):
                pass
        self.stop_scene()
        self.play_stop()
        if self.server is not None:
            for source in list(self.server.held):
                self.server.held[source].levels.clear()
        for source in ['session', 'session-pulse', 'scene', 'osc', 'http',
                       *(self.server.clients if self.server else ())]:
            self.release(source)
            self.clear_patterns(source)
        with self.lock:
            self.pattern_overrides.clear()
            self.push()
        self.log('All external levels released; PiShock STOP sent to every connected shocker', source='hub')

    def shutdown(self, wait: float = 2.5):
        self.stop_device_test()
        session, self.session = self.session, None
        if session is not None:
            session.hard_stop("bridge closing")
            session.close(wait=1.0)
        audio, self.audio = self.audio, None
        if audio is not None:
            audio.stop(wait=1.0)
        if self.server is not None:
            self.server.stop()
            self.server = None
        busy = self.ble_manager.shutdown(wait=wait) or []
        for name in busy:
            self.log(f"Bluetooth: {name} was still busy when the bridge closed. If it isn't found next time, "
                     "switch it off and on", source="dglab", level="warn")
        if self.service:
            self.service.stop()
            self.service = None

    # ------------------------------------------------------------------ Bluetooth
    def bluetooth_overview(self) -> list[dict]:
        """Every remembered DG-LAB/PawPrint device: its name, its role in the session (if any), its status."""
        from ..session.setup import bluetooth_order
        roles = dict(bluetooth_order(self.settings.session or {}))
        devices = getattr(self.ble_manager, "devices", {}) or {}
        rows = []
        for address, device in devices.items():
            rows.append({"address": address, "name": device.label, "role": roles.get(address, ""),
                         "status": self.dg_status.get(norm_address(address), "Disconnected")})
        rows.sort(key=lambda r: (not r["role"], list(roles).index(r["address"]) if r["address"] in roles else 0))
        return rows

    def bluetooth_reset(self) -> bool:
        """Reconnect the devices that aren't connected, one by one in the session's order (B1, B2, the DG-LAB
        outputs, the rest), each from a clean start. Connected devices are left alone: once dropped, PawPrints
        and the Coyote can't be found again until woken by hand (Diara's test). Devices the session doesn't use
        and that aren't connected stop retrying. Not while a session runs."""
        if self.session is not None and self.session.running:
            self.log("Bluetooth reset: end the session first (it would lose its buttons)", source="dglab",
                     level="warn")
            return False
        if getattr(self, "_bt_reset_running", False):
            return False
        from ..session.setup import bluetooth_order
        order = bluetooth_order(self.settings.session or {})
        self._bt_reset_running = True
        threading.Thread(target=self._bluetooth_reset, args=(order,), daemon=True, name="BluetoothReset").start()
        return True

    def _bluetooth_reset(self, order, settle_s: float = 1.5, per_device_s: float = 20.0):
        manager = self.ble_manager
        try:
            devices = getattr(manager, "devices", {}) or {}
            connected = lambda a: self.dg_status.get(norm_address(a)) == "Connected"
            missing = [a for a in devices if not connected(a)]
            if not missing:
                self.log("Bluetooth reset: every device is connected; nothing to do", source="dglab")
                return
            for address in missing:          # a clean start: drop any half-open attempt first
                manager.release(address)
            time.sleep(settle_s)
            manual = getattr(manager, "manual", set())
            for address, role in order:
                if address in devices and connected(address):
                    self.log(f"Bluetooth reset: {role} ({devices[address].label}) is connected; left alone",
                             source="dglab")
                    continue
                if address not in devices:
                    self.log(f"Bluetooth reset: {role} ({address}) isn't remembered; pair it on the DG-LAB page",
                             source="dglab", level="warn")
                    continue
                name = f"{role} ({devices[address].label})"
                inner = manager.managers.get(address)
                if inner is not None and address not in manual:
                    inner.set_auto_connect(True)
                manager.reconnect(address)
                started = time.monotonic()
                while (time.monotonic() - started < per_device_s
                       and self.dg_status.get(norm_address(address)) != "Connected"):
                    time.sleep(0.25)
                if self.dg_status.get(norm_address(address)) == "Connected":
                    self.log(f"Bluetooth reset: {name} connected ({time.monotonic() - started:.0f} s)",
                             source="dglab")
                else:
                    self.log(f"Bluetooth reset: {name} did not connect within {per_device_s:.0f} s. Switch it "
                             "off and on (a PawPrint: hold it until it blinks), then press Reset again",
                             source="dglab", level="warn")
            left = [d.label for a, d in devices.items() if a not in dict(order) and a in missing]
            if left:
                self.log("Bluetooth reset: left off (not used by this session): " + ", ".join(left), source="dglab")
        except Exception as exc:
            self.log(f"Bluetooth reset failed: {type(exc).__name__}: {exc}", source="dglab", level="warn")
        finally:
            self._bt_reset_running = False

    # ------------------------------------------------------------------ sessions
    def session_config(self):
        """The session settings with the Open WebUI key from DPAPI; raises ValueError when incomplete."""
        from ..session.config import SessionConfig
        cfg = SessionConfig.from_settings(self.settings.session)
        try:
            from ..credentials import load_secret
            cfg.api_key = load_secret("openwebui")
        except Exception:
            cfg.api_key = ""
        # Max shock on the PiShock page cuts every zap. What a session, a measurement or a story counts on must be
        # what really arrives (once: 60 % asked, 20 % sent, and "it doesn't sting" was right).
        for output in cfg.outputs:
            if output.id.startswith('pishock:') and output.id.endswith(':shock'):
                output.ceiling = min(output.ceiling, int(self.settings.max_shock_percent))
        return cfg.validate()

    def start_session(self, conductor=None, template=None, **runner_options) -> dict:
        from ..session.runner import SessionRunner
        from ..session.template import load_template
        if self.session is not None and self.session.running and self.session.core.state.value != 'ENDED':
            raise RuntimeError('A session is already running')
        if self.device_test is not None and self.device_test.running:
            raise RuntimeError(f'The {self.device_test.name} is running: stop it first')
        cfg = self.session_config()
        template = template or load_template(cfg.template)
        if template.hosted:                      # the Master hosts; Diara sets the length (0 = no limit)
            import dataclasses
            template = dataclasses.replace(template, minutes=float(cfg.session_minutes))
        cfg.kinds = {o.id: self._output_family(o.id) for o in cfg.outputs}
        try:
            cfg.patterns = self.session_pattern_library(cfg.wav_folder)
        except Exception as exc:
            cfg.patterns = {}
            self.log(f'Session: pattern library unavailable ({type(exc).__name__}: {exc})', source='session',
                     level='warn')
        play = self.settings.play or {}
        template, left_out = template.playable(
            pulls=bool(cfg.buttons.get('B3') or cfg.buttons.get('B4')), civet=bool(cfg.civet),
            mic=bool(play.get('enabled') and play.get('mic_enabled')))
        if left_out:
            self.log('Session: left out (hardware missing): '
                     + ', '.join(f'{name} ({why})' for name, why in left_out.items()), source='session')
        offline = [o.name for o in cfg.outputs if not self.output_connected(o.id)]
        if offline:
            note = ("Not connected at the start: " + ", ".join(offline) + ". Anything sent to them won't happen, "
                    "and your log says so (\"... failed: NAME - not connected\"). Don't promise what can't come.")
            import dataclasses
            template = dataclasses.replace(template, notes_for_master=list(template.notes_for_master) + [note])
            self.log('Session: not connected at the start: ' + ', '.join(offline) + ' (they do nothing until '
                     'connected)', source='session', level='warn')
        if conductor is None and not (cfg.openwebui_url and cfg.master_model_id and cfg.api_key):
            raise ValueError('Set the Open WebUI address, API key and model on the Settings page')
        for output in cfg.outputs:
            OutputId.parse(output.id)
        runner = SessionRunner(self, cfg, template, conductor, **runner_options)
        self.session = runner
        self._session_watchdog = False
        runner.start()
        self.push()                      # the session's own outputs may now take its levels
        self.log(f'Session started: {template.title}', source='session')
        self.bus.publish('session.state', runner.snapshot())
        return runner.snapshot()

    # ------------------------------------------------------------------ device test
    def start_live(self, kind, *args, **options) -> dict:
        """Start a device test, the getting ready or a story (session/live.py): one at a time, never next to a
        session. Its outputs' permission and its buttons' movement mode end with it."""
        if self.session is not None and self.session.running and self.session.core.state.value != 'ENDED':
            raise RuntimeError('End the session first')
        if self.device_test is not None and self.device_test.running:
            raise RuntimeError(f'The {self.device_test.name} is running: stop it first')
        cfg = self.session_config()
        cfg.kinds = {o.id: self._output_family(o.id) for o in cfg.outputs}
        run = kind(self, cfg, *args, **options)      # raises when it can't start; nothing has changed then
        self.device_test = run
        run.running = True
        self.push()
        needed = {b.split(':', 1)[-1].upper(): 2 if label in ('B1', 'B2') else 1
                  for label, b in run.buttons.items() if b and label in run.used_labels}
        needed.update({OutputId.parse(o.id).device.upper(): 1 for o in cfg.outputs
                       if o.id.startswith('dglab:') and run.uses_output(o)})
        self.ble_manager.prefer(needed)              # these come back fast when a link drops, B1 and B2 first
        run.start()
        return run.snapshot()

    def start_device_test(self, parts=None, **options) -> dict:
        """The six-minute test (or single parts of it)."""
        from ..session.devicetest import DeviceTest
        return self.start_live(DeviceTest, parts, **options)

    def start_getting_ready(self, parts=None, **options) -> dict:
        """Positions (how the buttons sit when you do and don't move) and feel (what stings, what feels good)."""
        from ..session.ready import GettingReady
        return self.start_live(GettingReady, parts, **options)

    def start_try(self, output_id: str, percent, seconds: float = 4.0, **options) -> dict:
        """Feel one number of the Strengths card: one output for a few seconds, or one zap."""
        from ..session.strengths import TryOut
        return self.start_live(TryOut, output_id, percent, seconds, **options)

    def start_story(self, name: str, scene: str = '', **options) -> dict:
        from ..session.storyplay import StoryRun
        return self.start_live(StoryRun, name, scene, **options)

    def stop_device_test(self) -> None:
        """Stop whichever of them runs."""
        if self.device_test is not None and self.device_test.running:
            self.device_test.stop()

    def live_ended(self) -> None:
        self.ble_manager.prefer({})

    def _watch_live(self, now: float) -> None:
        """A test or story whose thread hangs or died must not leave a level on."""
        run = self.device_test
        if run is not None and run.running and now - run.alive_at > 6 and not run.stalled:
            run.stalled = True
            self.log(f'The {run.name} stopped answering: every level released, PiShock STOP sent', source='session',
                     level='warn')
            run.stop('stopped answering')

    def live_status(self, kind) -> dict:
        """The running or last run of this kind, else its saved results."""
        run = self.device_test
        if isinstance(run, kind):
            return run.snapshot()
        return {'running': False, 'part': None, 'say': '', 'error': '', 'results': kind.load()}

    def story_status(self) -> dict:
        from ..session.storyplay import StoryRun
        run = self.device_test
        return run.snapshot() if isinstance(run, StoryRun) else {'running': False}

    def story_skip(self) -> None:
        """Leave this scene, without debt."""
        from ..session.storyplay import StoryRun
        if isinstance(self.device_test, StoryRun) and self.device_test.running:
            self.device_test.skip = True

    def story_voice(self, title: str, record: bool = False) -> dict:
        """How many lines of a story are recorded with the voice chosen now; ``record`` makes the missing ones."""
        from ..session import story
        from ..session.storyplay import every_line
        lines = every_line(story.load(title))
        missing = [i for i in lines if self.play_line_file(i['text'], i['tone']) is None]
        if record:
            for start in range(0, len(missing), 100):
                self.play_prepare(missing[start:start + 100], takes=1)
        return {'total': len(lines), 'ready': len(lines) - len(missing), **{
            k: self.play_status().get(k) for k in ('engine', 'device', 'tts', 'detail', 'pending')}}

    def story_check(self, title: str) -> dict:
        from ..session import story, toys
        cfg = self.session_config()
        cfg.kinds = {o.id: self._output_family(o.id) for o in cfg.outputs}
        return story.check(story.load(title), cfg, toys.load(), self.session_pattern_library(cfg.wav_folder))

    def device_test_status(self) -> dict:
        from ..session.devicetest import DeviceTest
        return self.live_status(DeviceTest)

    def getting_ready_status(self) -> dict:
        from ..session.ready import GettingReady
        return self.live_status(GettingReady)

    def _test_pawprint(self, options: dict) -> dict:
        """The buttons a test or story reads movement from right now are in movement mode (never saved); the others
        only report presses: ten messages a second less, each."""
        test = self.device_test
        if test is None:
            return options
        out = {address.upper(): dict(values) for address, values in options.items()}
        for label in test.used_labels if test.running else test.switched:
            address = test.buttons[label].split(':', 1)[-1].upper()
            if not address:
                continue
            # Afterwards the mode is always named: a button whose settings don't name one would otherwise keep
            # the movement mode, where a quick B1 tap can be missed.
            values = out.get(address, {})
            if test.running:
                out[address] = {**values, 'detection': 'raw' if label in test.raw_now else 'trigger',
                                'motion_events': False}       # Exact mode's own movement reports: nobody listens
            else:
                out[address] = {**values, 'detection': values.get('detection', 'trigger')}
        return out

    def output_level_now(self, output_id: str) -> int:
        """The level a DG-LAB device is being sent right now (0 when it reports nothing fresh)."""
        output = OutputId.parse(output_id)
        address = output.device.upper()
        frame = self.dg_frame.get(address)
        if not frame or time.monotonic() - self.dg_frame_time.get(address, 0) > 2:
            return 0
        return int(frame.get(output.channel, {}).get('level') or 0)

    def _permitted_roles(self) -> list:
        """The outputs a running session or device test may drive without *Allow external control*."""
        if self.device_test is not None and self.device_test.running:
            return list(self.device_test.cfg.outputs)
        session = self.session
        if session is None or session.core.state.value == 'ENDED':
            return []
        return list(session.cfg.outputs)

    def _session_channels(self) -> dict:
        """address -> channels the running session uses (its own permission; ends with the session)."""
        out: dict = {}
        for role in self._permitted_roles():
            output = OutputId.parse(role.id)
            if output.family == 'dglab':
                out.setdefault(output.device.upper(), set()).add(output.channel)
        return out

    def _output_family(self, output_id: str) -> str:
        output = OutputId.parse(output_id)
        if output.family == 'pishock':
            return 'pishock'
        device = self.ble_manager.devices.get(output.device.upper())
        if device is not None and device.kind in COYOTES:
            return 'coyote'
        return 'opossum' if device is not None else 'dglab'

    def output_connected(self, output_id: str) -> bool:
        """Is the device behind a session output connected right now? (checklist, display, brief)"""
        output = OutputId.parse(output_id)
        if output.family == 'pishock':
            return bool(self.service and getattr(self.service, 'broker', None) and self.service.broker.connected)
        return self.dg_status.get(output.device.upper()) == 'Connected'

    def _session_pishock_keys(self) -> set:
        keys = set()
        for role in self._permitted_roles():
            if role.id.startswith('pishock:'):
                output = OutputId.parse(role.id)
                keys.add(output.settings_key)
        return keys

    def session_hotkey(self, name: str) -> dict:
        if self.session is None:
            raise ConnectionError('No session is running')
        self.session.hotkey(name)
        return self.session.snapshot()

    def start_dry_run(self, latency_s: float = 3.0, late_every: int = 0) -> dict:
        """A session with a scripted Master: no Open WebUI needed. Everything else is real."""
        from ..session.conductor import ScriptedConductor
        return self.start_session(conductor=ScriptedConductor(latency_s=latency_s, late_every=late_every))

    def session_typed(self, text: str) -> None:
        """The participant typed on the Session page."""
        if self.session is None:
            raise ConnectionError('No session is running')
        self.session.typed(text)

    def session_status(self) -> dict:
        return self.session.snapshot() if self.session is not None else {'state': 'NONE'}

    def session_level(self, output_text: str, percent) -> dict:
        """A session's own level. The session's checklist chose this output and its ceiling (the state
        machine clamps first), so *Allow external control* is not needed here."""
        output = OutputId.parse(output_text)
        if output not in self.all_outputs():
            raise LookupError(f'No such output: {output.public}')
        return self._apply_level(output, 'session', percent)

    def session_pulse(self, output_text: str, intensity, seconds):
        """A zap from a session. PiShock: one command. DG-LAB (an e-stim or vibe channel in the pulse role): the
        channel at that strength for that long, on its current pattern, then back to its level."""
        output = OutputId.parse(output_text)
        if output.family == 'pishock':
            return self.pishock_pulse(output, intensity, seconds)
        if output not in self.all_outputs():
            raise LookupError(f'No such output: {output.public}')
        if self.dg_status.get(output.device.upper()) != 'Connected':
            raise ConnectionError('not connected')
        self._apply_level(output, 'session-pulse', intensity)
        seconds = max(0.1, min(15.0, float(seconds)))
        timer = threading.Timer(seconds, lambda: self._release_output(output, only='session-pulse'))
        timer.daemon = True
        timer.start()
        return None

    def session_pattern(self, output_text: str, pattern: str | None = None, audio_path: str | None = None) -> dict:
        """A session's pattern on a DG-LAB channel: a library pattern, an audio file, or None (back to saved).
        The session's own outputs need no *Allow external control*, like its levels."""
        output = OutputId.parse(output_text)
        if output not in self.all_outputs():
            raise LookupError(f'No such output: {output.public}')
        if output.family != 'dglab':
            raise ValueError('Waveforms apply to DG-LAB outputs only')
        key = (output.device, output.channel)
        if pattern is None and audio_path is None:
            with self.lock:
                if self.pattern_overrides.get(key, ('',))[0] == 'session':
                    self.pattern_overrides.pop(key, None)
                self.push()
            return {'output': output.public, 'pattern': self.saved_profile(*key).pattern}
        if audio_path is not None:
            from ..dglab_audio import import_audio_file
            clip = import_audio_file(audio_path)          # raises with the reason (format, silence, length)
            name = clip.audio_name

            def build(saved, clip=clip):
                return replace(saved, pattern='Audio Clip', audio_data=clip.audio_data, audio_name=clip.audio_name)
        else:
            name = pattern

            def build(saved, pattern=pattern):
                return replace_pattern(saved, pattern)
        build(self.saved_profile(*key)).validate()
        with self.lock:
            self.pattern_overrides[key] = ('session', build)
            self.push()
        self.bus.publish('dglab.pattern', {'output': output.public, 'pattern': name, 'source': 'session'})
        return {'output': output.public, 'pattern': name}

    def session_pattern_library(self, wav_folder: str = '') -> dict:
        """What a session may pick: the standard patterns plus the official waveforms for each device family,
        and every audio file in the folder Diara fills. {"coyote": [(label, key)], "opossum": [...],
        "audio": {name: path}, "folder": path}"""
        from ..dglab_patterns import BASIC_PATTERNS, official_for
        from ..session.library import audio_files, wav_folder_path
        folder = wav_folder_path(wav_folder)
        library = {'folder': str(folder), 'audio': audio_files(folder)}
        for family in ('coyote', 'opossum'):
            basic = [(name, name) for name in BASIC_PATTERNS]
            labels = {name.lower() for name in BASIC_PATTERNS}
            official = []
            for wave in official_for(family):
                label = wave.name if wave.name.lower() not in labels else f'DG {wave.name}'
                labels.add(label.lower())
                official.append((label, wave.key))
            library[family] = basic + official
        return library

    def session_ledger_reset(self) -> None:
        """Debt and points back to 0 (the Session page's debug button), in a running session or between them."""
        session = self.session
        if session is not None and session.running and session.core.state.value != 'ENDED':
            from ..session.actions import Event
            session.feed_threadsafe(Event('ledger_reset', {}))
        else:
            from ..session.ledger import Ledger
            from ..session.runner import ledger_path
            Ledger.load(ledger_path()).reset()
        self.log('Session: debt and points reset to 0', source='session')

    def session_ledger(self) -> dict:
        from ..session.ledger import Ledger
        from ..session.runner import ledger_path
        session = self.session
        ledger = (session.ledger if session is not None and session.running
                  else Ledger.load(ledger_path()))
        return {'debt': ledger.debt, 'points': ledger.points}

    def session_settings_changed(self) -> None:
        """Session page changes during a session (a ceiling, a zap limit, a rule) apply at once."""
        session = self.session
        if session is None or not session.running or session.core.state.value == 'ENDED':
            return
        from ..session.actions import Event
        from ..session.config import SessionConfig
        try:
            fresh = SessionConfig.from_settings(self.settings.session)
        except (ValueError, TypeError, KeyError):
            return
        session.feed_threadsafe(Event('settings', {'cfg': fresh}))

    def _session_b1(self, sensor: str, pressed: bool) -> None:
        """B1 stops the session here, on the main thread, before the event reaches the session: no game,
        script or Master code is between the button and the devices."""
        session = self.session
        if not pressed or session is None or not session.b1 or sensor.lower() != session.b1:
            return
        try:
            session.hard_stop('B1 pressed')
        except Exception:
            pass

    def _session_tick(self, now: float) -> None:
        session = self.session
        if session is None:
            return
        ended = session.core.state.value == 'ENDED'
        dead = session.thread is not None and not session.thread.is_alive() and not ended
        stalled = session.running and not ended and now - session.alive_at > 1.0
        if (dead or stalled) and not self._session_watchdog:
            self._session_watchdog = True
            for step in (lambda: self.release('session'), lambda: self.release('session-pulse'),
                         lambda: self.pishock_stop(reason='session stalled'),
                         self.play_stop):
                try:
                    step()
                except Exception:
                    pass
            self.log('The session stopped answering: every session level released, PiShock STOP sent',
                     source='session', level='warn')
        elif not (dead or stalled):
            self._session_watchdog = False
        testing = self.device_test is not None and self.device_test.running
        if ended and not testing and getattr(self, '_session_permitted', False):
            self.push()                  # the session's own permission ends with it
        changed = getattr(session, 'dirty', False) and now - self._session_published >= 0.08
        if changed or now - self._session_published >= 0.5:
            self._session_published = now
            session.dirty = False
            try:
                self.bus.publish('session.state', session.snapshot())
            except Exception:
                pass

    # ------------------------------------------------------------------ audio (play/hear)
    # Audio runs on its own thread; nothing here waits on it, and StopAll never touches it.
    def audio_sync(self, player_factory=None):
        """Start, restart or stop the audio subsystem to match settings.play."""
        with self._audio_lock:
            self._audio_sync(player_factory)

    def _audio_sync(self, player_factory=None):
        wanted = dict(self.settings.play or {})
        if wanted == self._audio_config and (self.audio is not None) == bool(wanted.get('enabled')):
            return
        self._audio_config = wanted
        cfg = None
        if wanted.get('enabled'):
            from ..play.config import PlayConfig
            try:
                cfg = PlayConfig.from_dict(wanted)
            except (ValueError, TypeError) as exc:
                self.log(f'Audio is off: {exc}', source='play', level='warn')
        if cfg is not None and self.audio is not None and not cfg.needs_restart(self.audio.cfg):
            try:
                self.audio.update(cfg)          # voices, tones, output, microphone: no model reload
                return
            except Exception as exc:
                self.log(f'Audio settings not applied live ({exc}); restarting audio', source='play', level='warn')
        old, self.audio = self.audio, None
        if old is not None:
            threading.Thread(target=old.stop, daemon=True, name='PlayStop').start()
        if cfg is None:
            return
        if player_factory is None:
            from ..play.player import Player as player_factory
        try:
            player = player_factory(cfg, self.bus.publish,
                                    lambda text, level='info': self.log(text, source='play', level=level))
            player.start()
            self.audio = player
        except Exception as exc:
            self.log(f'Audio could not start: {exc}', source='play', level='warn')

    def _player(self):
        if self.audio is None:
            raise ConnectionError('Audio is off (play.enabled in the settings, or the Voice page)')
        return self.audio

    def play_speak(self, text, tone='neutral', voice=None) -> dict:
        text = str(text or '').strip()
        if not text:
            raise ValueError('"text" is required')
        if len(text) > 400:
            raise ValueError('"text" is too long (400 characters at most; lines should be short)')
        if self.audio is None:
            self.bus.publish('play.spoken', {'id': None, 'interrupted': False, 'error': 'audio off'})
            return {'queued': False, 'reason': 'audio off'}
        return {'queued': True, 'speech': self.audio.speak(text, str(tone or 'neutral'), voice)}

    def play_prepare(self, lines, voice=None, takes=None) -> dict:
        if not isinstance(lines, list):
            raise ValueError('"lines" must be a list of {"text", "tone"}')
        for line in lines:
            if not isinstance(line, dict) or not str(line.get('text') or '').strip() \
                    or len(str(line.get('text'))) > 400:
                raise ValueError('each line needs "text" (at most 400 characters) and may have "tone"')
        return self._player().prepare(lines, voice, takes)

    def play_bank(self, action='list', voice=None, speech=None) -> dict:
        if action == 'list':
            return self._player().bank(voice)
        if action == 'clear':
            return {'removed': self._player().clear_bank(voice)}
        if action == 'reject':
            return self._player().reject(None if speech is None else int(speech))
        raise ValueError('"action" must be list, clear or reject')

    def play_stop(self) -> dict:
        """Silence: cut the line playing, drop queued lines, stop metronome and countdown. Never waits."""
        audio = self.audio
        return {'stopped': bool(audio is not None and audio.stop_audio())}

    def play_line_file(self, text, tone='neutral'):
        """The recording of a line that is already in the voice cache, or None."""
        return self.audio.line_file(text, tone) if self.audio is not None else None

    def play_skip(self, ids) -> dict:
        """Drop these spoken lines (ids from play_speak) if they are still playing or waiting."""
        return {'skipped': self.audio is not None and self.audio.skip(ids)}

    def play_voice(self, name=None) -> dict:
        player = self._player()
        return player.set_voice(name) if name else player.voices()

    def play_metronome(self, action='start', **options) -> dict:
        return self._player().metronome(action, **options)

    def play_countdown(self, action='start', **options) -> dict:
        return self._player().countdown(action, **options)

    def play_output(self, mode) -> dict:
        return self._player().set_output(mode)

    def play_sound(self, name) -> dict:
        from ..play.config import CUES
        if name not in CUES:
            raise ValueError(f'"name" must be one of {", ".join(CUES)}')
        if self.audio is None:
            return {'played': False, 'reason': 'audio off'}
        return {'played': self.audio.sound(name)}

    def play_mic(self, action='state') -> dict:
        if action not in ('enable', 'disable', 'state'):
            raise ValueError('"action" must be enable, disable or state')
        if self.audio is None:
            return {'enabled': False, 'running': False, 'muted': False, 'reason': 'audio off'}
        return self.audio.mic(action)

    def play_status(self) -> dict:
        return self.audio.status() if self.audio is not None else {'tts': False, 'detail': 'audio off'}

    def log(self, text: str, source: str = 'hub', level: str = 'info'):
        self.bus.publish('hub.log', {'text': text, 'source': source, 'level': level})

    # ------------------------------------------------------------------ settings
    def save(self, push: bool = True) -> bool:
        with self.lock:
            try:
                save_settings(self.settings, self.settings_path)
            except (ValueError, OSError) as exc:
                self.save_error = str(exc)
                return False
            self.save_error = None
            if push:
                self.push()
            return True

    def push(self):
        """Apply settings + temporary overrides to running devices (any thread)."""
        with self.lock:
            if self.service:
                self.service.update_settings()
            external = {}
            for address in self.ble_manager.devices:
                channels = [ch for ch in ('A', 'B')
                            if self.settings.external_allowed(dglab_output(address, ch).settings_key)]
                if channels:
                    external[address] = channels
            session = self._session_channels()
            pishock_keys = self._session_pishock_keys()
            self._session_permitted = bool(session or pishock_keys)
            if self.service is not None and getattr(self.service, 'controller', None) is not None:
                self.service.controller.session_keys = pishock_keys
            try:
                self.ble_manager.configure_outputs(
                    self.settings.dglab_enabled, self.settings.intiface_url, self.dglab_options(),
                    external=external,
                    pawprint=self._test_pawprint({**self.settings.civet, **self.settings.pawprint}),
                    session=session)
            except TypeError:   # an older manager without session permission
                self.ble_manager.configure_outputs(
                    self.settings.dglab_enabled, self.settings.intiface_url, self.dglab_options(),
                    external=external,
                    pawprint=self._test_pawprint({**self.settings.civet, **self.settings.pawprint}))
            if self.server is not None:
                self.server.reconfigure()
            elif self.settings.api_enabled or self.settings.osc_enabled or self.settings.http_enabled:
                self.ensure_server()
        self.audio_sync()

    def push_sensors(self) -> None:
        """Only the buttons' modes: the toys' settings and outputs aren't touched (any thread)."""
        with self.lock:
            self.ble_manager.configure_sensors(
                self._test_pawprint({**self.settings.civet, **self.settings.pawprint}))

    def saved_profile(self, address: str, channel: str) -> ChannelProfile:
        saved = self.settings.dglab_patterns.get(address, {}).get(channel)
        if saved:
            try:
                return ChannelProfile.parse(saved)
            except (ValueError, TypeError):
                pass
        device = self.ble_manager.devices.get(address)
        if device and device.kind in COYOTES:
            return ChannelProfile(amplitude=self.settings.dglab_coyote_waveform,
                                  frequency=self.settings.dglab_coyote_frequency,
                                  strength=self.settings.dglab_coyote_strength)
        return ChannelProfile()

    def active_profile(self, address: str, channel: str) -> ChannelProfile:
        saved = self.saved_profile(address, channel)
        override = self.pattern_overrides.get((address, channel))
        if not override:
            return saved
        try:
            return override[1](saved)
        except (ValueError, TypeError):
            return saved

    def dglab_options(self) -> dict:
        options = {}
        for address, device in list(self.ble_manager.devices.items()):
            models = {}
            if device.kind in VIRTUAL_MODELS:
                models = {ch: self.settings.model_letter(f'dg:{address}:{ch}', VIRTUAL_MODELS[device.kind][ch][0])
                          for ch in ('A', 'B')}
            options[address] = OutputOptions(
                self.settings.dglab_coyote_strength, self.settings.dglab_coyote_frequency,
                self.settings.dglab_coyote_waveform,
                profiles={ch: self.active_profile(address, ch) for ch in ('A', 'B')}, models=models,
                swap_channels=bool(self.settings.dglab_swap.get(address)))
        return options

    def set_external(self, output: OutputId, allowed: bool):
        """User toggle: may API/OSC/scenes drive this output? (main thread)"""
        self.settings.set_external(output.settings_key, allowed)
        if not allowed:
            self._release_output(output, keep='intiface')
            self._clear_overrides(lambda key, src: key == (output.device, output.channel))
        self.save()
        self.log(f'External control {"allowed" if allowed else "turned off"} for {self.output_name(output)}',
                 source='hub')

    # ------------------------------------------------------------------ PiShock
    @property
    def pishock_running(self) -> bool:
        return bool(self.service and self.service.running)

    def connect_pishock(self, api_key: str) -> bool:
        if self.pishock_running or (self.stopping_thread and self.stopping_thread.is_alive()):
            return False
        self.api_key = api_key
        self.service = self.service_factory(self.settings, api_key)
        self.service.start()
        self.set_pishock('Connecting…', 'busy')
        return True

    def disconnect_pishock(self):
        service = self.service
        self.service = None
        if service is None:
            return
        self.set_pishock('Disconnecting…', 'busy')

        def work():
            service.stop()
            self._internal.put(('pishock-stopped', None))

        self.stopping_thread = threading.Thread(target=work, daemon=True, name='PiShockStop')
        self.stopping_thread.start()

    def set_pishock(self, text: str, kind: str):
        self.pishock_text, self.pishock_kind = text, kind
        self.bus.publish('pishock.state', {'text': text, 'kind': kind})

    # ------------------------------------------------------------------ event pump
    # The window drains the queues itself (it has UI bookkeeping of its own) and
    # hands each event to observe_*; the headless runner calls pump().
    def observe_dg(self, kind, data):
        self._dg_event(kind, data, bookkeeping=False)

    def observe_pishock(self, kind, data):
        self._pishock_event(kind, data, bookkeeping=False)

    def pump(self, limit: int = 400):
        """Drain worker queues, update state, publish on the bus. Main thread only."""
        while True:
            try:
                kind, data = self._internal.get_nowait()
            except queue.Empty:
                break
            if kind == 'pishock-stopped':
                self.shocker_sessions.clear()
                self.set_pishock('Not connected', 'off')
                self.bus.publish('pishock.stopped', {'reason': 'disconnected'})
        for _ in range(limit):
            try:
                kind, data = self.dg_events.get_nowait()
            except queue.Empty:
                break
            self._dg_event(kind, data)
        service = self.service
        if service is not None:
            for _ in range(limit):
                try:
                    kind, data = service.events.get_nowait()
                except queue.Empty:
                    break
                self._pishock_event(kind, data)
            if not service.running and service.events.empty() and self.service is service:
                self.service = None   # ended by itself (e.g. wrong credentials)
                self.shocker_sessions.clear()
                self.set_pishock('Not connected', 'off')
                self.bus.publish('pishock.stopped', {'reason': 'ended'})
        self.tick()

    def _dg_event(self, kind, data, bookkeeping: bool = True):
        if kind == 'remembered' and bookkeeping:
            self.ble_manager.confirm(data)
            address = norm_address(data.address)
            updated = {norm_address(r['address']): r for r in self.settings.dglab_remembered_devices}
            updated[address] = data.serialize()
            self.settings.dglab_remembered_devices = list(updated.values())
            self.settings.dglab_remembered = {}
            self.settings.dglab_auto_connect = True
            self.ble_manager.set_auto_connect(True)
            self.save()
            self.log(f'Remembered {data.label}', source='dglab')
        elif kind == 'device-status':
            address, state = data
            self.dg_status[norm_address(address)] = state
            if state != 'Connected' and norm_address(address) in self.sensors:
                self.sensors[norm_address(address)]['connected'] = False
        elif kind == 'output-state':
            address, note = data
            self.dg_output_note[norm_address(address)] = note
        elif kind == 'output-frame':
            address, frame = data
            address = norm_address(address)
            self.dg_frame[address] = frame
            self.dg_output_note.pop(address, None)
            self.dg_frame_time[address] = time.monotonic()
        elif kind == 'intiface-state':
            address, channel, state = data
            self.dg_intiface[(norm_address(address), channel)] = state
        elif kind in ('pawprint', 'civet'):
            address, sub, payload = data
            address = norm_address(address)
            info = self.sensors.setdefault(address, {'connected': True, 'pressed': False, 'battery': None,
                                                     'reading': None, 'moving': False, 'kpa': None,
                                                     'squeezing': False, 'gesture': None})
            info['connected'] = True
            if sub == 'status':
                info['battery'] = payload.get('battery')
            elif sub == 'button':
                info['pressed'] = bool(payload.get('pressed'))
                if kind == 'pawprint':
                    self._session_b1(sensor_id(address, kind), bool(payload.get('pressed')))
            elif sub == 'motion':
                info['moving'] = bool(payload.get('moving'))
            elif sub == 'gesture':
                info['gesture'] = (payload.get('gesture'), time.monotonic())
            elif sub == 'raw':
                info['reading'] = payload
                info['reading_time'] = time.monotonic()
            elif sub == 'tilt':
                info['tilted'] = bool(payload.get('tilted'))
            elif sub == 'pressure':
                self._civet_pressure(address, info, payload)
                return
            elif sub in ('squeeze', 'relax'):
                info['squeezing'] = sub == 'squeeze'
            elif sub == 'stopped':
                detector = self.civet_detectors.get(address)
                if detector is not None and detector.squeezing:
                    detector.squeezing = info['squeezing'] = False
                    self.bus.publish('civet.relax', {'sensor': sensor_id(address, kind), 'reason': 'disconnected'})
                return
            self.bus.publish(f'{kind}.{sub}', {'sensor': sensor_id(address, kind), **payload})
            return
        self.bus.publish(f'dglab.{kind}', data)

    def _pishock_event(self, kind, data, bookkeeping: bool = True):
        if kind == 'broker':
            text = str(data)
            state = ('ok' if text.startswith('Connected') else
                     'busy' if text.startswith(('Authenticating', 'Reconnecting', 'Connecting')) else 'off')
            self.pishock_text, self.pishock_kind = {'Disconnected': 'Not connected'}.get(text, text), state
        elif kind == 'intiface-session':
            self.shocker_sessions[(data['uid'], data['mode'])] = data['state']
        elif kind == 'command':
            self.shocker_activity[(data['uid'], data['mode'])] = (data['text'], data['ok'], time.monotonic())
        elif kind == 'userid' and bookkeeping:
            self.settings.user_id = int(data)
            self.save(push=False)
        elif kind == 'devices' and bookkeeping:
            self.save(push=False)
        self.bus.publish(f'pishock.{kind}', data)

    # ------------------------------------------------------------------ catalogue
    def output_name(self, output: OutputId) -> str:
        if output.family == 'pishock':
            device = next((d for d in self.settings.devices if d.uid == output.device), None)
            return f'{device.name if device else output.device} / {output.channel}'
        device = self.ble_manager.devices.get(output.device)
        return f'{device.label if device else output.device} / channel {output.channel}'

    def all_outputs(self) -> list[OutputId]:
        result = [pishock_output(d.uid, mode) for d in self.settings.devices for mode in MODES]
        for address, device in list(self.ble_manager.devices.items()):
            if device.kind in OUTPUT_KINDS:
                result += [dglab_output(address, ch) for ch in ('A', 'B')]
        return result

    def describe_outputs(self) -> list[dict]:
        items = []
        for output in self.all_outputs():
            entry = {'id': output.public, 'family': output.family, 'name': self.output_name(output),
                     'allowed': self.settings.external_allowed(output.settings_key)}
            if output.family == 'pishock':
                device = next(d for d in self.settings.devices if d.uid == output.device)
                entry.update(kind=f'PiShock {output.channel}', paused=device.paused,
                             ready=bool(self.service and self.service.broker and self.service.broker.connected),
                             exposed_to_intiface=self.settings.is_enabled(output.device, output.channel),
                             accepts=['set', 'pulse'] if output.channel == 'vibration' else ['pulse', 'set'])
            else:
                device = self.ble_manager.devices[output.device]
                frame = self.dg_frame.get(output.device)
                fresh = frame and time.monotonic() - self.dg_frame_time.get(output.device, 0) <= 2
                entry.update(kind=device.kind, ready=self.dg_status.get(output.device) == 'Connected',
                             exposed_to_intiface=bool(self.settings.dglab_enabled.get(output.device, {})
                                                      .get(output.channel)),
                             level=(frame[output.channel]['level'] if fresh else 0),
                             pattern=self.active_profile(output.device, output.channel).pattern,
                             accepts=['set', 'pulse', 'pattern'])
            items.append(entry)
        return items

    def describe_sensors(self) -> list[dict]:
        items = []
        for address, device in list(self.ble_manager.devices.items()):
            if device.kind not in (PAWPRINT, CIVET):
                continue
            info = self.sensors.get(address, {})
            entry = {'kind': device.kind, 'name': device.label,
                     'connected': self.dg_status.get(address) == 'Connected', 'battery': info.get('battery')}
            if device.kind == PAWPRINT:
                entry.update(id=sensor_id(address), pressed=info.get('pressed', False),
                             moving=info.get('moving', False), reading=info.get('reading'))
            else:
                run = self.civet_runs.get(address)
                entry.update(id=sensor_id(address, 'civet'), kpa=info.get('kpa'),
                             squeezing=info.get('squeezing', False), level=info.get('level'),
                             calibrated=bool(self._civet_options(address).get('calibration')),
                             strength=info.get('strength'), drift_per_min=info.get('drift_per_min'),
                             recalibrate=info.get('recalibrate'), running=run[0] if run else None,
                             idle_leak_per_min=(self._civet_options(address).get('leak') or {}).get('rate_per_min'))
            items.append(entry)
        return items

    def sensor_value(self, sensor_text: str, what: str | None = None) -> float | None:
        """Current number from a sensor, None if stale.

        Civet: kPa, or ``what='level'`` for the clench level in % of the calibrated
        clench (follows drift; needs a calibration). Pawprint: acceleration 0..255.
        """
        family, _, _ = str(sensor_text).partition(':')
        info = self.sensors.get(parse_sensor(sensor_text), {})
        if not info.get('connected') or time.monotonic() - info.get('reading_time', 0) > 1.5:
            return None
        if family == 'civet':
            return info.get('level') if what == 'level' else info.get('kpa')
        reading = info.get('reading') or {}
        if what == 'tilt':   # 0..100: how far from the upright position (128 angle units = 100)
            return None if reading.get('tilt') is None else min(100.0, reading['tilt'] / 1.28)
        return reading.get(what or 'acceleration')

    def pawprint_set_upright(self, address: str) -> list[int]:
        """Store the Pawprint's current angles as its upright position (needs Motion & angles mode)."""
        address = norm_address(address)
        info = self.sensors.get(address, {})
        reading = info.get('reading')
        if not reading or time.monotonic() - info.get('reading_time', 0) > 1.5:
            raise ConnectionError('No angle readings: switch the Pawprint to “Motion & angles” and keep it connected')
        angles = [int(a) for a in reading['angle']]
        self.settings.pawprint.setdefault(address, {})['tilt_reference'] = angles
        self.save()
        return angles

    # ------------------------------------------------------------------ external control (any thread)
    def check_output(self, text: str) -> OutputId:
        output = OutputId.parse(text)
        if output not in self.all_outputs():
            raise LookupError(f'No such output: {output.public}')
        if not self.settings.external_allowed(output.settings_key):
            raise PermissionError(f'External control is off for {output.public} '
                                  '(turn on "Allow external control" in the app)')
        return output

    def set_level(self, output_text: str, source: str, percent) -> dict:
        return self._apply_level(self.check_output(output_text), source, percent)

    def _apply_level(self, output: OutputId, source: str, percent) -> dict:
        level = percent_to_level(percent)
        if output.family == 'pishock':
            if not self.service or not self.service.mixer:
                raise ConnectionError('PiShock is not connected')
            self.service.set_level(output.device, output.channel, source, level)
        else:
            if not self.ble_manager.set_level(output.device, output.channel, source, level):
                raise ConnectionError('DG-LAB controller is not available')
        return {'output': output.public, 'level': level * 5}

    def pishock_pulse(self, output: OutputId, intensity, seconds):
        """Returns a concurrent future resolving to (sent, text)."""
        if not self.service or not self.service.mixer:
            raise ConnectionError('PiShock is not connected')
        duration_ms = round(float(seconds) * 1000)
        if not 0 < duration_ms <= MAX_DURATION_MS:
            raise ValueError(f'Pulse length must be 0–{MAX_DURATION_MS / 1000:g} s')
        future = self.service.pulse(output.device, output.channel, int(round(float(intensity))), duration_ms)
        if future is None:
            raise ConnectionError('PiShock is not connected')
        return future

    def release(self, source: str, output_text: str | None = None):
        if output_text:
            self._release_output(OutputId.parse(output_text), only=source)
            return
        if self.service:
            self.service.release_source(source)
        self.ble_manager.release_source(source)

    def _release_output(self, output: OutputId, keep: str | None = None, only: str | None = None):
        if output.family == 'pishock':
            if self.service and self.service.mixer:
                mixer = self.service.mixer
                target = (output.device, output.channel)

                async def drop():
                    for src in list(mixer.sources(target)):
                        if (only is None or src == only) and src != keep:
                            await mixer.set(target, src, 0)
                self.service.dispatch(drop(), 'Release')
        else:
            manager = self.ble_manager.managers.get(output.device)
            if manager is not None and hasattr(manager, 'sources'):
                for src in list(manager.sources.get(output.channel, {})):
                    if (only is None or src == only) and src != keep:
                        manager.set_level(output.channel, src, 0)

    def set_pattern(self, output_text: str, source: str, pattern: str | None, amplitude=None) -> dict:
        """Temporarily switch a DG-LAB channel's waveform (not saved). None = back to saved."""
        output = self.check_output(output_text)
        if output.family != 'dglab':
            raise ValueError('Waveforms apply to DG-LAB outputs only')
        key = (output.device, output.channel)
        with self.lock:
            if pattern is None:
                self.pattern_overrides.pop(key, None)
            else:
                amp = None if amplitude is None else max(0, min(100, int(round(float(amplitude)))))

                def build(saved, pattern=pattern, amp=amp):
                    profile = replace_pattern(saved, pattern)
                    return replace(profile, amplitude=amp) if amp is not None else profile
                build(self.saved_profile(*key)).validate()      # refuse a bad pattern now, not at play time
                self.pattern_overrides[key] = (source, build)
            self.push()
        self.bus.publish('dglab.pattern', {'output': output.public, 'pattern': pattern, 'source': source})
        return {'output': output.public, 'pattern': self.active_profile(*key).pattern}

    def clear_patterns(self, source: str):
        self._clear_overrides(lambda key, src: src == source)

    def _clear_overrides(self, match):
        with self.lock:
            keys = [k for k, (src, _p) in self.pattern_overrides.items() if match(k, src)]
            for key in keys:
                self.pattern_overrides.pop(key, None)
            if keys:
                self.push()

    def sensor_light(self, sensor_text: str, color: str, blink: str | None = None, speed: str = 'slow') -> dict:
        address = parse_sensor(sensor_text)
        if address not in self.ble_manager.devices:
            raise LookupError(f'No such sensor: {sensor_text}')
        if color not in COLORS or (blink is not None and blink not in COLORS):
            raise ValueError(f'Colours: {", ".join(COLORS)}')
        packet = cmd_light(COLORS[color], COLORS[blink] if blink else None, speed if blink else None)
        device = self.ble_manager.devices[address]
        if device.kind != PAWPRINT:
            raise ValueError('Only the Pawprint has a light')
        if not self.ble_manager.sensor_command(address, packet):
            raise ConnectionError('Pawprint is not connected')
        return {'sensor': sensor_id(address), 'color': color}

    def sensor_zero(self, sensor_text: str) -> dict:
        """Civet: take the current pressure as zero."""
        address = parse_sensor(sensor_text)
        device = self.ble_manager.devices.get(address)
        if device is None or device.kind != CIVET:
            raise LookupError(f'No such Civet: {sensor_text}')
        if not self.ble_manager.sensor_command(address, cmd_zero()):
            raise ConnectionError('Civet is not connected')
        detector = self.civet_detectors.get(address)
        if detector is not None:
            detector.reset_reference()
        return {'sensor': sensor_id(address, 'civet')}

    # ------------------------------------------------------------------ Civet detection, calibration, tests
    def _civet_options(self, address: str) -> dict:
        return self.settings.civet.get(address, {})

    def civet_detector(self, address: str) -> Detector:
        """The detector for one Civet, rebuilt when its calibration changes."""
        options = self._civet_options(address)
        calibration = None
        if options.get('calibration'):
            try:
                calibration = Calibration.from_dict(options['calibration'])
            except (ValueError, KeyError, TypeError):
                calibration = None
        settings = DetectorSettings.for_options(options)
        detector = self.civet_detectors.get(address)
        if detector is None or detector.calibration != calibration:
            detector = self.civet_detectors[address] = Detector(calibration, settings)
        elif detector.settings != settings:
            detector.configure(settings)
        return detector

    def _civet_pressure(self, address: str, info: dict, payload: dict):
        kpa = payload.get('kpa')
        if kpa is None:
            return
        t = payload.get('t') or time.monotonic()
        sid = sensor_id(address, 'civet')
        detector = self.civet_detector(address)
        for kind, data in detector.feed(t, kpa):
            if kind == 'status':
                if data.get('recalibrate'):
                    info['recalibrate'] = data.get('reason')
                    self.log(f'Civet: {data["reason"]}; consider calibrating again', source='dglab', level='warn')
            self.bus.publish(f'civet.{kind}', {'sensor': sid, **data})
        snap = detector.snapshot()
        info.update(kpa=kpa, squeezing=snap['squeezing'], level=snap['level'], baseline=snap['baseline'],
                    strength=snap['strength'], drift_per_min=snap['drift_per_min'],
                    calibrated=snap['calibrated'], thresholds=snap['thresholds'], reading_time=time.monotonic())
        info.setdefault('history', deque(maxlen=150)).append(kpa)
        info.setdefault('baseline_history', deque(maxlen=150)).append(snap['baseline'])
        self.bus.publish('civet.pressure', {'sensor': sid, 'kpa': kpa, 'level': snap['level'],
                                            'baseline': snap['baseline'], 'squeezing': snap['squeezing']})
        run = self.civet_runs.get(address)
        if run is not None:
            self._civet_run_events(address, run[0], run[1].feed(t, kpa))

    def civet_start(self, address: str, kind: str, minutes: float = 0) -> dict:
        """Start 'calibrate', 'test' (prompted, needs a calibration) or 'leak' on one Civet."""
        address = norm_address(address)
        device = self.ble_manager.devices.get(address)
        if device is None or device.kind != CIVET:
            raise LookupError(f'No such Civet: {address}')
        if self.dg_status.get(address) != 'Connected':
            raise ConnectionError('The Civet is not connected')
        if address in self.civet_runs:
            raise ValueError(f'A {self.civet_runs[address][0]} is already running on this Civet')
        now = time.monotonic()
        if kind == 'calibrate':
            run = CalibrationRun(start=now)
        elif kind == 'test':
            detector = self.civet_detector(address)
            if not detector.calibrated:
                raise ValueError('Calibrate the Civet first')
            if not 5 <= minutes <= 180:
                raise ValueError('A prolonged test runs 5–180 minutes')
            run = PromptedTest(start=now, minutes=float(minutes), calibration=detector.calibration)
        elif kind == 'leak':
            if not 2 <= minutes <= 24 * 60:
                raise ValueError('A leak test runs 2 minutes to 24 hours')
            run = LeakRun(start=now, minutes=float(minutes))
        else:
            raise ValueError(f'Unknown Civet run: {kind!r}')
        self.civet_runs[address] = (kind, run)
        self.log(f'Civet {kind} started', source='dglab')
        first = run.begin(now)
        self.bus.publish(f'civet.{kind}', {'sensor': sensor_id(address, 'civet'), **first})
        return {'sensor': sensor_id(address, 'civet'), 'run': kind}

    def civet_stop(self, address: str, cancel: bool = False) -> dict:
        """Stop a running Civet run: cancel it, or (tests) finish early with what was recorded."""
        address = norm_address(address)
        run = self.civet_runs.get(address)
        if run is None:
            raise LookupError('Nothing is running on this Civet')
        kind, obj = run
        if cancel or kind == 'calibrate':
            obj.cancel()
            self._civet_run_events(address, kind, [obj.outcome()])
        else:
            self._civet_run_events(address, kind, obj.stop_early(time.monotonic()))
        return {'sensor': sensor_id(address, 'civet'), 'run': kind}

    def _civet_run_events(self, address: str, kind: str, items: list[dict]):
        sid = sensor_id(address, 'civet')
        for item in items:
            if item.get('phase') in ('done', 'failed'):
                self._civet_finished(address, kind, item)
            self.bus.publish(f'civet.{kind}', {'sensor': sid, **item})

    def _civet_finished(self, address: str, kind: str, outcome: dict):
        _kind, run = self.civet_runs.pop(address, (kind, None))
        options = self.settings.civet.setdefault(address, {})
        if outcome['phase'] == 'failed':
            self.log(f'Civet {kind} did not finish: {outcome["error"]}', source='dglab', level='warn')
            return
        if kind == 'calibrate':
            options['calibration'] = outcome['calibration']
            self.sensors.get(address, {}).pop('recalibrate', None)
            self.log(f'Civet calibrated: clench {outcome["calibration"]["amplitude"]:.2f} kPa over rest, '
                     f'noise {outcome["calibration"]["noise"]:.2f} kPa', source='dglab')
        elif kind == 'leak':
            options['leak'] = outcome['leak']
            self.log(f'Civet idle leak: {outcome["leak"]["rate_per_min"]} kPa/min '
                     f'({outcome["leak"]["drop_kpa"]} kPa over {outcome["leak"]["minutes"]} min)', source='dglab')
        if run is not None and kind in ('test', 'leak'):
            stamp = time.strftime('%Y%m%d-%H%M%S')
            path = config_directory() / 'civet_logs' / f'{kind}-{address.replace(":", "")}-{stamp}.csv'
            try:
                prompts = run.prompts if kind == 'test' else []
                save_recording(path, run.samples if kind == 'test' else run.seconds_avg, prompts,
                               run.calibration if kind == 'test' else None, note=kind)
                outcome['recording'] = str(path)
            except OSError as exc:
                self.log(f'Civet recording not saved: {exc}', source='dglab', level='warn')
        self.civet_results[address] = {'kind': kind, **outcome}
        self.save()

    def civet_apply(self, address: str, sensitivity: str, adaptive: bool) -> dict:
        """Use a sensitivity/adaptive choice (e.g. the prolonged test's recommendation)."""
        if sensitivity not in SENSITIVITY:
            raise ValueError(f'Sensitivity: {", ".join(SENSITIVITY)}')
        options = self.settings.civet.setdefault(norm_address(address), {})
        options['sensitivity'], options['adaptive'] = sensitivity, bool(adaptive)
        self.save()
        return {'sensitivity': sensitivity, 'adaptive': bool(adaptive)}

    def tick(self):
        """Time-outs for Civet runs, the session watchdog (call regularly from the main thread)."""
        now = time.monotonic()
        for address, (kind, run) in list(self.civet_runs.items()):
            self._civet_run_events(address, kind, run.tick(now))
        self._session_tick(now)
        self._watch_live(now)

    def snapshot(self) -> dict:
        return {'version': __version__, 'outputs': self.describe_outputs(), 'sensors': self.describe_sensors(),
                'pishock': {'state': self.pishock_text, 'connected': self.pishock_kind == 'ok'}}
