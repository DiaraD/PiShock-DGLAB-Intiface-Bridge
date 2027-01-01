"""Main window: header, sidebar navigation, pages, and all event routing.

Behaviour notes carried over from v0.2.x (see HANDOVER.md):
- No ARM/E-stop controls, no confirmation pop-ups for shock, and the GUI never
  sends PiShock ``m=e`` on its own. "Expose Shock" is a persistent switch.
- Toggles (expose, auto-reconnect) are persisted on their own. They no longer
  depend on the PiShock timing form being valid (v0.2.4 bug: a half-typed
  number elsewhere silently prevented an Expose toggle from being applied).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from collections import deque
from dataclasses import replace
from tkinter import ttk, messagebox

from .. import __version__
from ..models import MODES, LOVENSE_MODELS, Settings, Shocker, config_directory, load_settings_or_default, save_settings
from ..credentials import load_api_key, store_api_key, clear_api_key
from ..service import BridgeService
from ..intiface import probe_intiface
from ..dglab_ble import diagnose_dglab, compare_scans, summarize_observation
from ..dglab_connection import DGMultiConnectionManager, RememberedDevice
from ..dglab_patterns import ChannelProfile
from ..hub import Hub
from . import theme
from .theme import C, F, S
from .widgets import NavButton, StatusPill

# (settings key, label, unit, low, high, step, group, help)
def running_version() -> str:
    """The commit this is: written by build_windows.bat into a build, else read from the git folder."""
    import sys
    from pathlib import Path
    try:
        if getattr(sys, 'frozen', False):
            from .._build import COMMIT
            return COMMIT
        git = Path(__file__).resolve().parents[2] / '.git'
        head = (git / 'HEAD').read_text().strip()
        if head.startswith('ref: '):
            loose = git / head[5:]
            head = (loose.read_text().strip() if loose.exists() else next(
                line.split()[0] for line in (git / 'packed-refs').read_text().splitlines() if line.endswith(head[5:])))
        return f'{head[:7]}, not a build'
    except Exception:
        return 'version unknown'


TIMING_FIELDS = (
    ('shock_ms', 'Shock duration', 's', 0, 15, .1, 'Durations',
     'Sent once per accepted trigger as a single PiShock shock with this duration (d). '
     'Slider jitter or zero never shortens it. 0 = shocks are not sent.'),
    ('vibration_ms', 'Vibration pulse', 's', 0, 15, .1, 'Durations',
     'Length of each vibration command. Repeats only while fresh Intiface input keeps arriving. '
     '0 = vibration is not sent.'),
    ('beep_ms', 'Beep pulse', 's', 0, 15, .1, 'Durations', 'Length of each beep command. 0 = beeps are not sent.'),
    ('test_beep_ms', 'Test beep', 's', 0, 15, .1, 'Durations',
     'Length of the “Test beep” button (longer is easier to notice).'),
    ('max_pulse_ms', 'Max duration', 's', 0, 15, .1, 'Durations',
     'Extra cap applied to every PiShock command duration. 0 = no extra cap '
     '(PiShock itself allows up to 15 s).'),
    ('shock_cooldown_ms', 'Shock cooldown', 's', 0, 600, .5, 'Cooldowns',
     'Minimum time after a shock finishes before another shock is accepted. 0 is allowed.'),
    ('vibration_gap_ms', 'Vibration cooldown', 's', 0, 600, .5, 'Cooldowns',
     'Minimum time between vibration commands. 0 is allowed.'),
    ('beep_cooldown_ms', 'Beep cooldown', 's', 0, 600, .5, 'Cooldowns',
     'Minimum time between beeps. 0 is allowed.'),
    ('max_shock_percent', 'Max shock', '%', 0, 100, 1, 'Limits & triggers',
     'Shock intensity ceiling. Intiface 100 % is clamped to this. 0 = shocks are not sent.'),
    ('shock_threshold_percent', 'Shock trigger', '%', 0, 100, 1,
     'Limits & triggers', 'Intiface level at or above which the shock device fires. 0 = any non-zero input '
     '(releasing the slider never fires).'),
    ('beep_threshold_percent', 'Beep trigger', '%', 0, 100, 1, 'Limits & triggers',
     'Intiface level at or above which the beep device fires. 0 = any non-zero input.'),
    ('input_zero_grace_ms', 'Input grace', 's', 0, 5, .05, 'Limits & triggers',
     'Brief zero samples from OSC shorter than this are ignored for vibration. 0 = no grace.'),
)
SECONDS_FIELDS = {key for key, _l, unit, *_ in TIMING_FIELDS if unit == 's'}


def norm(address: str) -> str:
    return address.upper().replace('-', ':')


class MainWindow:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title(f'PiShock · DG-LAB Bridge {__version__}')
        self.settings, settings_warning = load_settings_or_default()
        theme.apply_theme(root, dark=self.settings.ui_dark)
        self._initial_geometry()

        # The hub owns devices, settings and live state; this window is one of its
        # clients (the API, OSC and scene player are the others).
        self.hub = Hub(self.settings, dg_factory=DGMultiConnectionManager)
        self.bus_events = self.hub.bus.subscribe()

        # ---- runtime state (survives a UI rebuild, e.g. theme switch) ----
        self.stopping_thread: threading.Thread | None = None
        self.listeners: dict[str, list] = {}
        self.log_entries: deque = deque(maxlen=1500)
        self.last_error = ''
        self.pishock_text, self.pishock_kind = 'Not connected', 'off'
        self.intiface_text = 'Idle'
        hub = self.hub   # shared dicts: the hub and the window see the same live state
        self.shocker_activity = hub.shocker_activity
        self.shocker_sessions = hub.shocker_sessions
        self.dg_status = hub.dg_status
        self.dg_output_note = hub.dg_output_note
        self.dg_frame = hub.dg_frame
        self.dg_frame_time = hub.dg_frame_time
        self.dg_intiface = hub.dg_intiface
        self.sensors = hub.sensors
        self.server_status: dict = {}
        self.dg_live_profiles: dict[tuple[str, str], ChannelProfile] = {}
        self.dg_commit_jobs: dict[tuple[str, str], str] = {}
        self.dg_selected: str | None = None
        self.dg_channel = 'A'
        self.ble_scan_events: queue.Queue = queue.Queue()
        self.ble_connection_events: queue.Queue = hub.dg_events
        self.probe_events: queue.Queue = queue.Queue()
        self.ui_events: queue.Queue = queue.Queue()
        self.ble_scan_running = False
        self.ble_scan_mode = ''
        self.ble_baseline = None
        self.ble_candidates = []
        self.probe_running = False
        self.probe_result = ('Not tested yet', 'off')
        self.page_name = 'dashboard'
        self.form_dirty = False

        self.saved_key = ''
        if sys.platform == 'win32':
            try:
                self.saved_key = load_api_key()
            except Exception:
                self.last_error = 'The saved API key could not be decrypted; enter it again.'

        # PiShock form variables live on the window so they survive rebuilds.
        self.vars = {
            'username': tk.StringVar(value=self.settings.username),
            'api_key': tk.StringVar(),
            'user_id': tk.StringVar(value=str(self.settings.user_id or '')),
            'intiface_url': tk.StringVar(value=self.settings.intiface_url),
        }
        for key, *_rest in TIMING_FIELDS:
            value = getattr(self.settings, key)
            self.vars[key] = tk.StringVar(value=f'{value / 1000:g}' if key in SECONDS_FIELDS else str(value))
        for key in ('username', 'user_id', 'intiface_url', 'api_key', *[f[0] for f in TIMING_FIELDS]):
            self.vars[key].trace_add('write', lambda *_: self._mark_dirty())
        self.form_dirty = False

        self.hub.start()
        if self.ble_manager.devices:
            self.dg_selected = next(iter(self.ble_manager.devices))

        self.build_ui()
        COMMIT = running_version()
        self.log(f'PiShock · DG-LAB Bridge {__version__} ({COMMIT}) started. Log file: {config_directory() / "bridge.log"}',
                 source='app')
        if settings_warning:
            self.set_error(settings_warning)
            self.log(settings_warning, source='app', level='error')
        elif self.last_error:
            self.set_error(self.last_error)
        if self.settings.shock_ms < 4000:
            self.log(f'Saved shock duration is {self.settings.shock_ms / 1000:g}s (the 4s default for new '
                     'installs does not overwrite saved settings).', source='pishock')
        self.root.after(100, self._poll_events)
        self.root.after(1000, self._tick)
        if self.settings.pishock_autoconnect and self.saved_key and self.settings.username:
            self.root.after(600, self.connect_pishock)
        self.root.after(100, self._animate)
        self.root.protocol('WM_DELETE_WINDOW', self.close)

    # ------------------------------------------------------------------ layout
    def _initial_geometry(self):
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        w, h = min(S(1220), sw - S(60)), min(S(820), sh - S(90))
        self.root.minsize(min(S(860), sw - S(40)), min(S(560), sh - S(80)))
        geometry = self.settings.ui_geometry
        if geometry:
            try:
                size = geometry.split('+')[0]
                gw, gh = (int(v) for v in size.split('x'))
                if 400 <= gw <= sw + 50 and 300 <= gh <= sh + 50:
                    self.root.geometry(size)
                    return
            except ValueError:
                pass
        self.root.geometry(f'{w}x{h}')

    def build_ui(self):
        from .pages import (DashboardPage, PiShockPage, DGLabPage, WaveformsPage, IntifacePage, LogPage,
                            SettingsPage, ControlPage, ScenesPage, VoicePage,
                            SessionPage, StoriesPage)
        for child in self.root.winfo_children():
            child.destroy()
        self.listeners.clear()
        self.root.configure(bg=C.bg)

        shell = tk.Frame(self.root, bg=C.bg)
        shell.pack(fill='both', expand=True)
        # sidebar
        side = tk.Frame(shell, bg=C.sidebar, width=S(212))
        side.pack(side='left', fill='y')
        side.pack_propagate(False)
        brand = tk.Frame(side, bg=C.sidebar)
        brand.pack(fill='x', padx=S(16), pady=(S(18), S(16)))
        logo = tk.Canvas(brand, width=S(30), height=S(30), bg=C.sidebar, highlightthickness=0)
        logo.pack(side='left')
        logo.create_oval(0, 0, S(30), S(30), fill=C.accent, outline='')
        logo.create_polygon(S(17), S(5), S(9), S(17), S(15), S(17), S(12), S(26), S(22), S(12),
                            S(16), S(12), fill=C.on_accent, outline='')
        names = tk.Frame(brand, bg=C.sidebar)
        names.pack(side='left', padx=(S(10), 0))
        tk.Label(names, text='Bridge', bg=C.sidebar, fg=C.text, font=F.title).pack(anchor='w')
        tk.Label(names, text='PiShock · DG-LAB · API · OSC', bg=C.sidebar, fg=C.faint,
                 font=F.tiny).pack(anchor='w')
        self.nav: dict[str, NavButton] = {}
        for name, icon, text in (('dashboard', '◉', 'Dashboard'), ('pishock', '⚡', 'PiShock'),
                                 ('dglab', '⦿', 'DG-LAB devices'), ('waveforms', '∿', 'Waveforms'),
                                 ('intiface', '⇄', 'Intiface'), ('control', '⌘', 'Control'),
                                 ('session', '◉', 'Session'), ('stories', '❥', 'Stories'),
                                 ('scenes', '▶', 'Scenes'),
                                 ('voice', '♪', 'Voice'),
                                 ('log', '☰', 'Activity log')):
            button = NavButton(side, icon, text, lambda n=name: self.show_page(n))
            button.pack(fill='x')
            self.nav[name] = button
        foot = tk.Frame(side, bg=C.sidebar)
        foot.pack(side='bottom', fill='x')
        settings_nav = NavButton(foot, '⚙', 'Settings', lambda: self.show_page('settings'))
        settings_nav.pack(fill='x')
        self.nav['settings'] = settings_nav
        tk.Label(foot, text=f'v{__version__}', bg=C.sidebar, fg=C.faint, font=F.tiny).pack(
            anchor='w', padx=S(16), pady=(S(6), S(14)))

        main = tk.Frame(shell, bg=C.bg)
        main.pack(side='left', fill='both', expand=True)
        # header
        header = tk.Frame(main, bg=C.bg)
        header.pack(fill='x', padx=S(22), pady=(S(16), S(4)))
        self.page_title = tk.Label(header, text='', bg=C.bg, fg=C.text, font=F.h1)
        self.page_title.pack(side='left')
        right = tk.Frame(header, bg=C.bg)
        right.pack(side='right')
        self.pill_pishock = StatusPill(right, 'PiShock', C.bg)
        self.pill_intiface = StatusPill(right, 'Intiface', C.bg)
        self.pill_dglab = StatusPill(right, 'DG-LAB', C.bg)
        for pill in (self.pill_pishock, self.pill_intiface, self.pill_dglab):
            pill.pack(side='left', padx=(0, S(8)))
        self.connect_button = ttk.Button(right, text='Connect PiShock', style='Accent.TButton',
                                         command=self.toggle_pishock)
        self.connect_button.pack(side='left', padx=(S(4), 0))
        # error banner
        self.banner = tk.Frame(main, bg=C.blend(C.danger, .14, C.bg), highlightthickness=1,
                               highlightbackground=C.blend(C.danger, .45, C.bg))
        self.banner_text = tk.Label(self.banner, text='', bg=self.banner['bg'], fg=C.text, font=F.small,
                                    justify='left', anchor='w')
        self.banner_text.pack(side='left', fill='x', expand=True, padx=S(12), pady=S(8))
        for text, command in (('✕', self.clear_error), ('Copy', self._copy_error)):
            link = tk.Label(self.banner, text=text, bg=self.banner['bg'], fg=C.muted, font=F.small,
                            cursor='hand2', padx=S(8))
            link.pack(side='right')
            link.bind('<Button-1>', lambda e, c=command: c())
        self.banner_anchor = tk.Frame(main, bg=C.bg, height=1)
        self.banner_anchor.pack(fill='x')
        self.page_host = tk.Frame(main, bg=C.bg)
        self.page_host.pack(fill='both', expand=True)
        self.banner_text.bind('<Configure>', lambda e: self.banner_text.configure(
            wraplength=max(S(200), e.width - S(10))))

        self.pages = {
            'dashboard': DashboardPage(self, self.page_host),
            'pishock': PiShockPage(self, self.page_host),
            'dglab': DGLabPage(self, self.page_host),
            'waveforms': WaveformsPage(self, self.page_host),
            'intiface': IntifacePage(self, self.page_host),
            'control': ControlPage(self, self.page_host),
            'scenes': ScenesPage(self, self.page_host),
            'voice': VoicePage(self, self.page_host),
            'session': SessionPage(self, self.page_host),
            'stories': StoriesPage(self, self.page_host),
            'log': LogPage(self, self.page_host),
            'settings': SettingsPage(self, self.page_host),
        }
        self.show_page(self.page_name)
        self.set_error(self.last_error)
        self.refresh_header()

    TITLES = {'dashboard': 'Dashboard', 'pishock': 'PiShock', 'dglab': 'DG-LAB devices',
              'waveforms': 'Waveforms', 'intiface': 'Intiface', 'control': 'Control (API · OSC)',
              'scenes': 'Scenes', 'voice': 'Voice', 'session': 'Session',
              'stories': 'Stories', 'log': 'Activity log', 'settings': 'Settings'}

    def show_page(self, name: str):
        self.page_name = name
        for key, page in self.pages.items():
            if key == name:
                page.frame.pack(fill='both', expand=True)
                if hasattr(page, 'on_show'):
                    page.on_show()
            else:
                page.frame.pack_forget()
        for key, button in self.nav.items():
            button.set_selected(key == name)
        self.page_title.configure(text=self.TITLES.get(name, ''))

    def set_theme(self, dark: bool):
        if bool(dark) != C.dark:
            self.toggle_theme()

    def toggle_theme(self):
        dark = not C.dark
        self.settings.ui_dark = dark
        self.persist(push=False)
        for job in self.dg_commit_jobs.values():
            try:
                self.root.after_cancel(job)
            except tk.TclError:
                pass
        for key in list(self.dg_commit_jobs):
            self._commit_profile(*key)
        theme.apply_theme(self.root, dark=dark)
        self.build_ui()

    # ------------------------------------------------------------- pub / sub
    def on(self, topic: str, callback):
        self.listeners.setdefault(topic, []).append(callback)

    def off(self, topic: str, callback):
        try:
            self.listeners.get(topic, []).remove(callback)
        except ValueError:
            pass

    def emit(self, topic: str, *args):
        for callback in list(self.listeners.get(topic, ())):
            try:
                callback(*args)
            except tk.TclError:
                pass  # widget destroyed during a rebuild
            except Exception as exc:
                # One page's error must never stop the rest: an error escaping here also skipped every later
                # event in the same batch, which froze the Session Display. Logged once per kind of error.
                key = (topic, getattr(callback, '__qualname__', repr(callback)), type(exc).__name__)
                seen = self.__dict__.setdefault('_emit_errors', set())
                if key not in seen:
                    seen.add(key)
                    self.log(f'Display/page error ({topic}, {key[1]}): {type(exc).__name__}: {exc}',
                             source='app', level='warn')

    # ------------------------------------------------------------- logging
    def log(self, message: str, source: str = 'app', level: str = 'info'):
        now = dt.datetime.now()
        entry = (now.strftime('%H:%M:%S'), message, source, level)
        self.log_entries.append(entry)
        try:
            path = config_directory() / 'bridge.log'
            path.parent.mkdir(exist_ok=True, parents=True)
            if path.exists() and path.stat().st_size > 1_000_000:
                path.replace(path.with_suffix('.old.log'))
            with path.open('a', encoding='utf-8') as handle:
                handle.write(f'[{now:%Y-%m-%d %H:%M:%S}] [{source}] {message}\n')
        except OSError:
            pass
        self.emit('log', entry)

    def set_error(self, message: str):
        self.last_error = message or ''
        if not hasattr(self, 'banner'):
            return
        if self.last_error:
            self.banner_text.configure(text='⚠  ' + self.last_error)
            self.banner.pack(fill='x', padx=S(22), pady=(S(6), S(2)), after=self.banner_anchor)
        else:
            self.banner.pack_forget()

    def clear_error(self):
        self.set_error('')

    def _copy_error(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.last_error)

    def copy_text(self, text: str, what: str = 'Text'):
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.log(f'{what} copied to clipboard', source='app')

    def open_log_folder(self):
        folder = config_directory()
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if sys.platform == 'win32':
                os.startfile(str(folder))
            elif sys.platform == 'darwin':
                subprocess.Popen(['open', str(folder)])
            else:
                subprocess.Popen(['xdg-open', str(folder)])
        except Exception:
            messagebox.showinfo('Log folder', f'Open this folder manually:\n{folder}')

    # ------------------------------------------------------------- settings
    def set_var_quietly(self, key: str, value: str):
        """Update a form field from code without flagging unsaved changes."""
        was = self.form_dirty
        self.vars[key].set(value)
        if not was and self.form_dirty:
            self.form_dirty = False
            self.emit('form-dirty', False)

    def _mark_dirty(self):
        if not self.form_dirty:
            self.form_dirty = True
            self.emit('form-dirty', True)

    # ---- hub-owned objects, kept as attributes for the pages (and tests) ----
    @property
    def service(self) -> BridgeService | None:
        return self.hub.service

    @service.setter
    def service(self, value):
        self.hub.service = value

    @property
    def ble_manager(self):
        return self.hub.ble_manager

    def persist(self, push: bool = True) -> bool:
        """Save non-secret settings as they are now (no form parsing)."""
        try:
            save_settings(self.settings)
        except (ValueError, OSError) as exc:
            self.set_error(f'Settings could not be saved: {exc}')
            return False
        if push:
            self.hub.push()
        return True

    def parse_form(self, quiet: bool = False) -> bool:
        """Copy the PiShock/Intiface form into settings after validating it."""
        candidate = replace(self.settings, enabled=self.settings.enabled, devices=self.settings.devices)
        try:
            candidate.username = self.vars['username'].get().strip()
            uid = self.vars['user_id'].get().strip()
            candidate.user_id = int(uid) if uid else 0
            candidate.intiface_url = self.vars['intiface_url'].get().strip()
            for key, label, unit, low, high, *_ in TIMING_FIELDS:
                raw = self.vars[key].get().strip().replace(',', '.')
                try:
                    number = float(raw)
                except ValueError:
                    raise ValueError(f'{label}: enter a number') from None
                if not low <= number <= high:
                    raise ValueError(f'{label} must be between {low:g} and {high:g} {unit}')
                setattr(candidate, key, round(number * 1000) if key in SECONDS_FIELDS else int(round(number)))
            candidate.validate()
        except (ValueError, TypeError) as exc:
            if not quiet:
                messagebox.showerror('Check settings', str(exc))
            return False
        for key in ('username', 'user_id', 'intiface_url', *[f[0] for f in TIMING_FIELDS]):
            setattr(self.settings, key, getattr(candidate, key))
        return True

    def save_form(self) -> bool:
        if not self.parse_form():
            return False
        key = self.vars['api_key'].get().strip()
        if key:
            if sys.platform == 'win32':
                try:
                    store_api_key(key)
                except Exception:
                    messagebox.showerror('API key', 'Windows could not encrypt and store the API key.')
                    return False
                self.saved_key = key
                self.set_var_quietly('api_key', '')
            else:
                self.saved_key = key  # memory only: DPAPI is Windows-only
                self.log('API key kept in memory only (Windows DPAPI unavailable on this OS)', source='pishock')
        if not self.persist():
            return False
        self.form_dirty = False
        self.emit('form-dirty', False)
        self.emit('credentials')
        self.log('Settings saved', source='app')
        return True

    def reset_timing_defaults(self):
        """Put the factory defaults into the timing form (saved with Save)."""
        defaults = Settings()
        for key, *_rest in TIMING_FIELDS:
            value = getattr(defaults, key)
            self.vars[key].set(f'{value / 1000:g}' if key in SECONDS_FIELDS else str(value))
        self.log('Timing & limits reset to defaults in the form (not saved yet)', source='app')

    def set_model(self, key: str, letter: str, default: str):
        """Change what a virtual device "shows as" in Intiface; it re-registers."""
        try:
            self.settings.set_model_letter(key, letter, default)
        except ValueError as exc:
            self.set_error(str(exc))
            return
        self.persist()
        self.log(f'Intiface model for {key} set to Lovense {LOVENSE_MODELS[letter]} '
                 '(the device re-registers in Intiface)', source='intiface')
        self.emit('models')

    def forget_key(self):
        try:
            clear_api_key()
        except OSError:
            pass
        self.saved_key = ''
        self.set_var_quietly('api_key', '')
        self.emit('credentials')
        self.log('Stored API key deleted', source='pishock')

    # ------------------------------------------------------------- PiShock
    @property
    def pishock_running(self) -> bool:
        return bool(self.service and self.service.running)

    def toggle_pishock(self):
        if self.pishock_running:
            self.disconnect_pishock()
        else:
            self.connect_pishock()

    def connect_pishock(self):
        if self.pishock_running:
            return
        if self.stopping_thread and self.stopping_thread.is_alive():
            self.log('Still disconnecting; try again in a moment', source='pishock')
            return
        if not self.parse_form():
            self.show_page('pishock')
            return
        key = self.vars['api_key'].get().strip() or self.saved_key
        if not self.settings.username or not key:
            self.set_error('Enter your PiShock username and API key on the PiShock page first.')
            self.show_page('pishock')
            return
        if not self.save_form():
            return
        self.clear_error()
        self.service = BridgeService(self.settings, key)
        self.service.start()
        self.set_pishock('Connecting…', 'busy')
        self.log('Connecting to PiShock. Intiface devices register after the broker answers.', source='pishock')

    def disconnect_pishock(self):
        service = self.service
        self.service = None
        if service is None:
            return
        self.set_pishock('Disconnecting…', 'busy')

        def work():
            service.stop()
            self.ui_events.put(('pishock-stopped', None))

        self.stopping_thread = threading.Thread(target=work, daemon=True, name='PiShockStop')
        self.stopping_thread.start()

    def set_pishock(self, text: str, kind: str):
        self.pishock_text, self.pishock_kind = text, kind
        self.hub.set_pishock(text, kind)
        self.refresh_header()
        self.emit('pishock')

    def editing_devices_allowed(self) -> bool:
        if self.pishock_running:
            self.set_error('Disconnect PiShock before changing shocker IDs, so no command is routed to an old ID.')
            return False
        return True

    def set_mode_exposed(self, uid: str, mode: str, value: bool):
        self.settings.set_enabled(uid, mode, value)
        if mode == 'shock':
            self.log(f'Shock {"exposed" if value else "hidden"} for {uid} (saved)', source='pishock')
        else:
            self.log(f'{mode.title()} {"exposed" if value else "hidden"} for {uid}', source='pishock')
        self.persist()
        self.emit('shocker-exposure', uid, mode)

    def add_shocker(self, client: int, shocker: int, name: str) -> bool:
        if not self.editing_devices_allowed():
            return False
        device = Shocker(client, shocker, (name or f'Shocker {shocker}')[:80])
        if any(d.uid == device.uid for d in self.settings.devices):
            self.set_error(f'{device.uid} is already in the list.')
            return False
        self.settings.devices.append(device)
        self.log(f'Shocker added: {device.name} ({device.uid})', source='pishock')
        self.persist()
        self.emit('shockers')
        return True

    def remove_shocker(self, uid: str):
        if not self.editing_devices_allowed():
            return
        self.settings.devices = [d for d in self.settings.devices if d.uid != uid]
        self.settings.enabled.pop(uid, None)
        self.log(f'Shocker removed: {uid}', source='pishock')
        self.persist()
        self.emit('shockers')

    def test_shocker(self, uid: str, kind: str):
        if not (self.service and self.service.broker and self.service.broker.connected):
            self.set_error('Connect PiShock first to test a shocker ID.')
            return
        self.log(f'Test {kind} requested for {uid} (a broker ACK does not confirm the hardware reacted)',
                 source='pishock')
        if kind == 'beep':
            self.service.test_selected_beep(uid)
        else:
            self.service.test_selected_vibration(uid)

    # ------------------------------------------------------------- Intiface probe
    def probe_intiface(self):
        if self.probe_running:
            return
        url = self.vars['intiface_url'].get().strip()
        try:
            Settings(intiface_url=url).validate()
        except ValueError as exc:
            self.probe_result = (str(exc), 'error')
            self.emit('probe')
            return
        self.probe_running = True
        self.probe_result = ('Testing the Device WebSocket… (no PiShock or DG-LAB output)', 'busy')
        self.emit('probe')
        self.log('Intiface-only test started; no device commands are sent', source='intiface')

        def worker():
            self.probe_events.put(asyncio.run(probe_intiface(url)))

        threading.Thread(target=worker, daemon=True, name='IntifaceProbe').start()

    # ------------------------------------------------------------- DG-LAB
    def dglab_options(self):
        return self.hub.dglab_options()

    def saved_profile(self, address: str, channel: str) -> ChannelProfile:
        return self.hub.saved_profile(address, channel)

    def profile(self, address: str, channel: str) -> ChannelProfile:
        """Current profile including un-committed edits (for previews)."""
        return self.dg_live_profiles.get((address, channel)) or self.saved_profile(address, channel)

    def stage_profile(self, address: str, channel: str, profile: ChannelProfile, source=None,
                      immediate: bool = False):
        """Preview at once; save + apply after a short pause (no extra BLE packet)."""
        key = (address, channel)
        self.dg_live_profiles[key] = profile
        self.emit('dg-profile', address, channel, source)
        old = self.dg_commit_jobs.pop(key, None)
        if old is not None:
            self.root.after_cancel(old)
        if immediate:
            self._commit_profile(address, channel)
        else:
            self.dg_commit_jobs[key] = self.root.after(300, lambda: self._commit_profile(address, channel))

    def _commit_profile(self, address: str, channel: str):
        self.dg_commit_jobs.pop((address, channel), None)
        profile = self.dg_live_profiles.get((address, channel))
        if profile is None:
            return
        try:
            payload = profile.serialize()
        except ValueError:
            return
        if self.settings.dglab_patterns.get(address, {}).get(channel) == payload:
            return
        self.settings.dglab_patterns.setdefault(address, {})[channel] = payload
        self.persist()

    def set_dg_exposed(self, address: str, channel: str, value: bool):
        self.settings.dglab_enabled.setdefault(address, {})[channel] = bool(value)
        device = self.ble_manager.devices.get(address)
        label = device.label if device else address
        self.log(f'{label} channel {channel}: {"exposed to" if value else "hidden from"} Intiface', source='dglab')
        self.persist()
        self.emit('dg-exposure', address, channel)
        self.emit('dg-live')

    # ------------------------------------------------------------- external control (API / OSC / scenes)
    def set_external(self, output_text: str, value: bool):
        from ..hub.ids import OutputId
        self.hub.set_external(OutputId.parse(output_text), bool(value))
        self.emit('external')

    def apply_control_settings(self, **changes) -> bool:
        """Validate and save API/OSC settings in one go; the server follows at once."""
        from ..hub.server import new_token
        candidate = replace(self.settings)
        for key, value in changes.items():
            setattr(candidate, key, value)
        if (candidate.api_enabled or candidate.http_enabled) and not candidate.api_token:
            candidate.api_token = new_token()
        try:
            candidate.validate()
        except ValueError as exc:
            self.set_error(f'Not saved: {exc}')
            return False
        for key in (*changes, 'api_token'):
            setattr(self.settings, key, getattr(candidate, key))
        self.clear_error()
        ok = self.persist()
        self.emit('server')
        return ok

    def voice_installer(self):
        if getattr(self, '_voice_installer', None) is None:
            from ..play.install import Installer
            self._voice_installer = Installer()
        return self._voice_installer

    # ------------------------------------------------------------ sessions
    def apply_session_settings(self, **changes) -> bool:
        """Check and save session settings (devices, roles, ceilings, rules, the Master's address)."""
        from ..session.config import OutputRole, SessionConfig
        candidate = {**(self.settings.session or {}), **changes}
        try:
            cfg = SessionConfig.from_settings(candidate)
            problems = [p for o in cfg.outputs for p in o.validate()]
            names = [o.name for o in cfg.outputs]
            if len(names) != len(set(names)):
                problems.append('two outputs have the same name')
            if any(not str(w).strip() or ' ' in str(w).strip() for w in cfg.spoken_stop_words):
                problems.append('the spoken safeword is one word')
            if not 128 <= int(cfg.master_max_tokens) <= 16384:
                problems.append("the Master's answer limit is 128 to 16384 tokens")
            if problems:
                raise ValueError('; '.join(problems))
        except (ValueError, TypeError, KeyError) as exc:
            self.set_error(f'Not saved: {exc}')
            return False
        self.settings.session = candidate
        self.clear_error()
        saved = self.persist(push=False)
        try:
            self.hub.session_settings_changed()     # a running session takes the new limits at once
        except Exception:
            pass
        return saved

    def session_key(self) -> str:
        try:
            from ..credentials import load_secret
            return load_secret('openwebui')
        except Exception:
            return ''

    def store_session_key(self, value: str) -> None:
        from ..credentials import store_secret
        store_secret('openwebui', value)

    def forget_session_key(self) -> None:
        try:
            from ..credentials import clear_secret
            clear_secret('openwebui')
        except Exception:
            pass

    def session_model_ready(self) -> bool:
        session = self.settings.session or {}
        return bool(session.get('openwebui_url') and session.get('master_model_id') and self.session_key())

    def apply_play_settings(self, **changes) -> bool:
        """Validate and save speech/microphone settings; audio follows at once."""
        from ..play.config import PlayConfig
        candidate = {**(self.settings.play or {}), **changes}
        try:
            PlayConfig.from_dict(candidate)
        except (ValueError, TypeError) as exc:
            self.set_error(f'Not saved: {exc}')
            return False
        self.settings.play = candidate
        self.clear_error()
        return self.persist()

    def new_api_token(self):
        from ..hub.server import new_token
        self.apply_control_settings(api_token=new_token())
        self.log('New API token created; clients using the old one were disconnected', source='api')

    def set_dg_swap(self, address: str, value: bool):
        if value:
            self.settings.dglab_swap[address] = True
        else:
            self.settings.dglab_swap.pop(address, None)
        self.log(f'{address}: channels A/B {"swapped" if value else "normal"}', source='dglab')
        self.persist()

    def set_sensor_option(self, family: str, address: str, key: str, value):
        """Pawprint / Civet options (applied to a connected sensor at once)."""
        store = self.settings.pawprint if family == 'pawprint' else self.settings.civet
        store.setdefault(address, {})[key] = value
        self.persist()

    def set_autoconnect(self, value: bool):
        self.settings.pishock_autoconnect = bool(value)
        self.persist(push=False)

    def release_all_external(self):
        self.hub.release_all_external()
        self.emit('scene', 'scene.state', {'playing': False})

    def sensor_light(self, address: str, colour: str):
        from ..hub.ids import sensor_id
        try:
            self.hub.sensor_light(sensor_id(address), colour)
        except (ValueError, LookupError, ConnectionError) as exc:
            self.log(f'Pawprint light: {exc}', source='dglab', level='warn')

    def pawprint_set_upright(self, address: str):
        try:
            angles = self.hub.pawprint_set_upright(address)
        except ConnectionError as exc:
            self.set_error(str(exc))
            return
        self.clear_error()
        self.log(f'Pawprint upright position set to {angles}', source='dglab')

    def civet_start(self, address: str, kind: str, minutes: float = 0) -> bool:
        try:
            self.hub.civet_start(address, kind, minutes)
        except (ValueError, LookupError, ConnectionError) as exc:
            self.set_error(str(exc))
            return False
        self.clear_error()
        return True

    def civet_stop(self, address: str, cancel: bool = False):
        try:
            self.hub.civet_stop(address, cancel=cancel)
        except LookupError:
            pass

    def civet_apply(self, address: str, sensitivity: str, adaptive: bool):
        self.hub.civet_apply(address, sensitivity, adaptive)
        self.emit('dg-devices')

    def sensor_zero(self, address: str):
        from ..hub.ids import sensor_id
        try:
            self.hub.sensor_zero(sensor_id(address, 'civet'))
            self.log('Civet pressure zeroed', source='dglab')
        except (ValueError, LookupError, ConnectionError) as exc:
            self.log(f'Civet zero: {exc}', source='dglab', level='warn')

    def play_scene_file(self, name: str):
        from ..hub.scenes import load_scene_file, SceneError
        try:
            scene = load_scene_file(name)
            future = self.hub.play_scene(scene)
        except (SceneError, ConnectionError) as exc:
            self.set_error(f'Scene not started: {exc}')
            return

        def done(f):
            exc = f.exception()
            if exc is not None:
                self.ui_events.put(('scene-error', f'Scene not started: {exc}'))
        future.add_done_callback(done)

    def stop_scene(self):
        self.hub.stop_scene()

    def signal_scene(self, name: str):
        server = self.hub.server
        if server is not None and server.player is not None and server.loop is not None:
            server.loop.call_soon_threadsafe(server.player.signal, name)

    def scene_status(self) -> dict:
        server = self.hub.server
        return server.player.status() if server is not None and server.player is not None else {'playing': False}

    def dg_connected(self, address: str) -> bool:
        return self.dg_status.get(address) == 'Connected'

    def channel_status(self, address: str, channel: str) -> tuple[str, str]:
        exposed = self.settings.dglab_enabled.get(address, {}).get(channel, False)
        state = self.dg_status.get(address, 'Disconnected')
        frame = self.dg_frame.get(address)
        note = self.dg_output_note.get(address, '')
        if not exposed:
            return 'Not exposed to Intiface', 'off'
        if state != 'Connected':
            return f'Bluetooth: {state.lower()}', ('busy' if 'retry' in state.lower() else 'off')
        if note.startswith('BLE writer ended'):
            return note, 'error'
        if frame and time.monotonic() - self.dg_frame_time.get(address, 0) <= 2:
            entry = frame[channel]
            samples = entry['samples']
            return (f"Streaming · input {entry['level']}% · slots {min(samples)}–{max(samples)}% · "
                    f"#{frame['packet_count']}", 'ok')
        if frame:
            return 'No recent BLE writes (last packet is stale)', 'warn'
        return note or 'Connected · waiting for first BLE write', 'busy'

    def playhead(self, address: str, channel: str) -> float | None:
        frame = self.dg_frame.get(address)
        if not frame:
            return None
        age = time.monotonic() - self.dg_frame_time.get(address, 0)
        if age > 2:
            return None
        duration = self.profile(address, channel).duration_seconds()
        return (((frame['packet_count'] - 1) * .1 + age) % duration) / duration

    def pair_device(self, found) -> None:
        try:
            candidate = RememberedDevice(found.address, found.device_type, (found.name or found.device_type)[:80])
        except ValueError as exc:
            self.set_error(f'Cannot pair: {exc}')
            return
        self.ble_manager.pair(candidate)
        self.dg_status[norm(candidate.address)] = 'Pairing…'
        self.log(f'Pairing {candidate.label} ({candidate.kind}); it is remembered once connected', source='dglab')
        self.emit('dg-devices')

    def forget_device(self, address: str):
        device = self.ble_manager.devices.get(address)
        self.ble_manager.forget(address)
        self.settings.dglab_enabled.pop(address, None)
        self.settings.dglab_patterns.pop(address, None)
        self.settings.dglab_remembered_devices = [
            d for d in self.settings.dglab_remembered_devices if norm(d.get('address', '')) != address]
        self.settings.dglab_remembered = {}
        self.settings.dglab_manual = [a for a in self.settings.dglab_manual if a.upper() != address.upper()]
        for store in (self.dg_status, self.dg_output_note, self.dg_frame, self.dg_frame_time):
            store.pop(address, None)
        for key in [k for k in self.dg_intiface if k[0] == address]:
            self.dg_intiface.pop(key, None)
        if self.dg_selected == address:
            self.dg_selected = next(iter(self.ble_manager.devices), None)
        self.persist()
        self.log(f'Forgot {device.label if device else address} (Windows Bluetooth pairing is unchanged)',
                 source='dglab')
        self.emit('dg-devices')

    def rename_device(self, address: str, label: str):
        device = self.ble_manager.devices.get(address)
        label = label.strip()[:80]
        if not device or not label or label == device.label:
            return
        renamed = RememberedDevice(device.address, device.kind, label)
        self.ble_manager.devices[address] = renamed
        manager = self.ble_manager.managers.get(address)
        if manager is not None and getattr(manager, 'remembered', None) is not None:
            manager.remembered = renamed
        self.settings.dglab_remembered_devices = [
            renamed.serialize() if norm(d.get('address', '')) == address else d
            for d in self.settings.dglab_remembered_devices]
        self.persist(push=False)
        self.log(f'Renamed {device.label} → {label}', source='dglab')
        self.emit('dg-devices')

    def reconnect_device(self, address: str | None = None):
        if not self.settings.dglab_auto_connect:
            self.set_auto_connect(True)
        self.ble_manager.reconnect(address)
        self.log('Reconnecting ' + (self.ble_manager.devices[address].label
                                    if address in self.ble_manager.devices else 'all remembered devices'),
                 source='dglab')

    def set_device_auto(self, address: str, value: bool):
        """One remembered device: reconnect by itself, or only when Reconnect is pressed."""
        key = address.upper().replace('-', ':')
        manual = [a for a in self.settings.dglab_manual if a.upper() != key]
        if not value:
            manual.append(key)
        self.settings.dglab_manual = manual
        self.ble_manager.set_device_auto(key, value)
        self.persist(push=False)
        label = self.ble_manager.devices[key].label if key in self.ble_manager.devices else key
        self.log(f'{label}: ' + ('connects by itself' if value else 'connects only when you press Reconnect'),
                 source='dglab')
        self.emit('dg-devices')

    def set_auto_connect(self, value: bool):
        self.settings.dglab_auto_connect = bool(value)
        self.ble_manager.set_auto_connect(bool(value))
        self.persist(push=False)
        self.emit('dg-auto')

    def scan_dglab(self, mode: str = 'normal'):
        if self.ble_scan_running:
            return
        if mode == 'compare' and self.ble_baseline is None:
            self.emit('scan', 'Run the baseline scan (controller OFF) first.', 'warn')
            return
        self.ble_scan_running = True
        self.ble_scan_mode = mode
        seconds = 7 if mode == 'normal' else 15
        self.emit('scan', f'Scanning Bluetooth for {seconds} seconds…', 'busy')

        def work():
            try:
                report = asyncio.run(diagnose_dglab(seconds))
                if report.matched:
                    status = (f'Found {len(report.matched)} DG-LAB controller(s) among '
                              f'{report.total_visible} nearby Bluetooth devices.')
                else:
                    status = (f'No DG-LAB controller found ({report.total_visible} Bluetooth devices seen, '
                              f'{report.unnamed_count} unnamed). Put the controller in pairing mode and scan again.')
                details = '; '.join(f'{d.device_type} ({d.name}, {d.address})' for d in report.matched) \
                    or 'No DG-LAB name in advertisements'
                candidates = [o for o in report.observations if o.candidate_reason]
                if candidates:
                    details += '; service/name candidates: ' + ' | '.join(
                        summarize_observation(o) for o in candidates[:8])
                details += '; other advertised names: ' + (', '.join(report.other_names[:15]) or 'none')
                if mode == 'baseline':
                    status += ' Baseline recorded — now switch the controller ON and run Compare.'
                elif mode == 'compare':
                    new = compare_scans(self.ble_baseline, report)
                    status += f' {len(new)} new Bluetooth address(es) since the baseline.'
                    details += ('; newly seen (strongest first): ' + ' | '.join(
                        summarize_observation(o) for o in new[:12])) if new else (
                        '; no new addresses — the controller may not be advertising or may be connected elsewhere')
                self.ble_scan_events.put((status, details, mode, report))
            except ImportError:
                self.ble_scan_events.put(('Bluetooth support unavailable (the bleak package is missing).',
                                          '', 'error', None))
            except Exception as exc:
                code = getattr(exc, 'winerror', None) or getattr(exc, 'errno', None)
                suffix = f' (code {code})' if code is not None else ''
                self.ble_scan_events.put((f'Bluetooth scan failed: {type(exc).__name__}{suffix}. '
                                          'Check that Bluetooth is on.', '', 'error', None))

        threading.Thread(target=work, daemon=True, name='DG-LAB-BLE-Scanner').start()

    # ------------------------------------------------------------- header
    def refresh_header(self):
        if not hasattr(self, 'pill_pishock'):
            return
        self.pill_pishock.set(self.pishock_text, self.pishock_kind)
        sessions = list(self.shocker_sessions.values()) + list(self.dg_intiface.values())
        registered = sessions.count('registered')
        if registered:
            self.pill_intiface.set(f'{registered} registered', 'ok')
        elif 'connecting' in sessions:
            self.pill_intiface.set('Waiting', 'busy')
        else:
            self.pill_intiface.set('Idle', 'off')
        total = len(self.ble_manager.devices)
        connected = sum(1 for a in self.ble_manager.devices if self.dg_connected(a))
        if not total:
            self.pill_dglab.set('None', 'off')
        else:
            self.pill_dglab.set(f'{connected}/{total} connected',
                                'ok' if connected == total else ('busy' if connected else 'off'))
        running = self.pishock_running
        self.connect_button.configure(text='Disconnect PiShock' if running else 'Connect PiShock',
                                      style='TButton' if running else 'Accent.TButton')
        if hasattr(self, 'nav'):
            self.nav['pishock'].set_badge('●' if running else '', self.pishock_kind)
            self.nav['dglab'].set_badge(f'{connected}/{total}' if total else '',
                                        'ok' if total and connected == total else 'off')
            errors = sum(1 for e in list(self.log_entries)[-200:] if e[3] == 'error')
            self.nav['log'].set_badge(str(errors) if errors else '', 'error')

    # ------------------------------------------------------------- event loop
    def _classify(self, message: str) -> str:
        lower = message.lower()
        if any(word in lower for word in ('failed', 'error', 'rejected', 'unsuccessful', 'ended:')):
            return 'warn'
        return 'info'

    def _poll_events(self):
        try:
            self._drain()
        finally:
            self.root.after(120, self._poll_events)

    def _drain(self):
        self.hub.tick()
        for _ in range(2000):   # hub bus: logs and state from the API, OSC and scenes
            try:
                topic, data = self.bus_events.get_nowait()
            except queue.Empty:
                break
            if topic == 'hub.log':
                self.log(data['text'], source=data.get('source', 'hub'), level=data.get('level', 'info'))
            elif topic == 'hub.server':
                self.server_status = data
                self.emit('server')
            elif topic in ('civet.calibrate', 'civet.test', 'civet.leak'):
                self.emit('civet-run', topic, data)
            elif topic.startswith(('play.', 'hear.')):
                self.emit('audio', topic, data)
            elif topic.startswith('session.'):
                self.emit('session', topic, data)
            elif topic.startswith('scene.'):
                if topic == 'scene.error':
                    self.log(f'Scene "{data["name"]}" step {data["step"]}: {data["error"]}', source='scene',
                             level='error')
                self.emit('scene', topic, data)
        while True:
            try:
                kind, data = self.ui_events.get_nowait()
            except queue.Empty:
                break
            if kind == 'scene-ai':
                self.emit('scene-ai', data)
            elif kind == 'scene-error':
                self.set_error(data)
                self.log(data, source='scene', level='error')
            elif kind == 'pishock-stopped':
                self.shocker_sessions.clear()
                self.set_pishock('Not connected', 'off')
                self.emit('shockers')
                self.log('PiShock disconnected (no automatic PiShock STOP is sent)', source='pishock')

        while True:
            try:
                status, detail, mode, report = self.ble_scan_events.get_nowait()
            except queue.Empty:
                break
            self.ble_scan_running = False
            if mode == 'baseline':
                self.ble_baseline = report
            if report is not None and mode in ('normal', 'compare'):
                self.ble_candidates = list(report.matched)
            kind = 'error' if mode == 'error' else ('ok' if report is not None and report.matched else 'warn')
            self.emit('scan', status, kind)
            self.log('Bluetooth scan: ' + status + (' ' + detail if detail else ''), source='dglab',
                     level='warn' if kind == 'error' else 'info')

        changed_live = False
        while True:
            try:
                kind, data = self.ble_connection_events.get_nowait()
            except queue.Empty:
                break
            self.hub.observe_dg(kind, data)
            if kind == 'remembered':
                self.ble_manager.confirm(data)
                address = norm(data.address)
                updated = {norm(r['address']): r for r in self.settings.dglab_remembered_devices}
                updated[address] = data.serialize()
                self.settings.dglab_remembered_devices = list(updated.values())
                self.settings.dglab_remembered = {}
                self.settings.dglab_auto_connect = True
                self.ble_manager.set_auto_connect(True)
                if self.dg_selected is None:
                    self.dg_selected = address
                self.persist()
                self.emit('dg-devices')
            elif kind == 'device-status':
                address, state = data
                self.dg_status[norm(address)] = state
                changed_live = True
            elif kind == 'output-state':
                address, note = data
                self.dg_output_note[norm(address)] = note
                changed_live = True
            elif kind == 'output-frame':
                address, frame = data
                address = norm(address)
                self.dg_frame[address] = frame
                self.dg_output_note.pop(address, None)
                self.dg_frame_time[address] = time.monotonic()
                changed_live = True
            elif kind == 'intiface-state':
                address, channel, state = data
                self.dg_intiface[(norm(address), channel)] = state
                changed_live = True
            elif kind in ('pawprint', 'civet'):
                changed_live = True
            elif kind == 'status':
                self.log(data, source='dglab', level=self._classify(data))
        if changed_live:
            self.refresh_header()
            self.emit('dg-live')

        while True:
            try:
                result = self.probe_events.get_nowait()
            except queue.Empty:
                break
            self.probe_running = False
            good = result.startswith('DeviceType request received')
            self.probe_result = (result, 'ok' if good else 'error')
            self.emit('probe')
            self.log('Intiface test: ' + result, source='intiface', level='info' if good else 'warn')

        service = self.service
        if service is not None:
            for _ in range(80):
                try:
                    kind, data = service.events.get_nowait()
                except queue.Empty:
                    break
                self._service_event(kind, data)
            if not service.running and service.events.empty() and self.service is service:
                # The worker ended by itself (e.g. wrong credentials).
                self.service = None
                self.shocker_sessions.clear()
                self.set_pishock('Not connected', 'off')
                self.emit('shockers')

    def _service_event(self, kind: str, data):
        self.hub.observe_pishock(kind, data)
        if kind == 'broker':
            text = str(data)
            state = ('ok' if text.startswith('Connected') else
                     'busy' if text.startswith(('Authenticating', 'Reconnecting', 'Connecting')) else 'off')
            self.set_pishock({'Disconnected': 'Not connected'}.get(text, text), state)
        elif kind == 'intiface':
            self.intiface_text = str(data)
            self.refresh_header()
        elif kind == 'intiface-session':
            self.shocker_sessions[(data['uid'], data['mode'])] = data['state']
            self.refresh_header()
            self.emit('shocker-live', data['uid'], data['mode'])
        elif kind == 'command':
            self.shocker_activity[(data['uid'], data['mode'])] = (data['text'], data['ok'], time.monotonic())
            self.emit('shocker-live', data['uid'], data['mode'])
        elif kind == 'userid':
            self.set_var_quietly('user_id', str(data))
            self.settings.user_id = int(data)
            self.persist(push=False)
        elif kind == 'devices':
            self.persist(push=False)
            self.emit('shockers')
        elif kind == 'modes-changed':
            self.emit('shockers')
            self.log(str(data), source='pishock')
        elif kind == 'error':
            self.set_error(str(data))
            self.log(str(data), source='pishock', level='error')
        else:
            text = str(data)
            source = 'intiface' if text.lower().startswith(('intiface', 'intiface input')) else 'pishock'
            self.log(text, source=source, level=self._classify(text))

    def _tick(self):
        """Once a second: age out stale live data."""
        try:
            if self.dg_frame:
                self.emit('dg-live')
                self.refresh_header()
        finally:
            self.root.after(1000, self._tick)

    def _animate(self):
        """Smooth playheads while DG-LAB frames are streaming (10 fps)."""
        try:
            now = time.monotonic()
            if any(now - t <= 2 for t in self.dg_frame_time.values()):
                self.emit('playhead')
        finally:
            self.root.after(100, self._animate)

    # ------------------------------------------------------------- shutdown
    def close(self):
        try:
            self.settings.ui_geometry = self.root.geometry()[:40]
            for key in list(self.dg_commit_jobs):
                self._commit_profile(*key)
            save_settings(self.settings)
        except Exception:
            pass
        try:
            self.root.configure(cursor='watch')
            self.root.update_idletasks()
        except tk.TclError:
            pass
        # Close Bluetooth links cleanly so controllers can advertise again at once. Up to 6 s: a link still
        # held by Windows after the bridge is gone keeps its place on the adapter, and a PawPrint then needs
        # pairing mode. What happened is written to bridge.log before the window goes.
        self.hub.shutdown(wait=6.0)
        try:
            while True:
                kind, data = self.ble_connection_events.get_nowait()
                if kind == 'status':
                    self.log(data, source='dglab', level=self._classify(data))
        except queue.Empty:
            pass
        except Exception:
            pass
        try:
            self._drain()
        except Exception:
            pass
        self.root.destroy()


def main():
    theme.enable_windows_dpi_awareness()
    root = tk.Tk()
    MainWindow(root)
    root.mainloop()
