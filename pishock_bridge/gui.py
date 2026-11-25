"""Small Windows-friendly Tk/ttk GUI; no web server or embedded browser."""
from __future__ import annotations
import datetime as dt
import json
import asyncio
import threading
import os
import queue
import subprocess
import sys
import time
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog, filedialog
from pathlib import Path
from .models import MODES, Settings, Shocker, config_directory, load_settings, save_settings
from .credentials import load_api_key, store_api_key, clear_api_key
from .service import BridgeService
from .intiface import probe_intiface, virtual_address, MODE_MODELS
from .dglab_ble import diagnose_dglab, compare_scans, summarize_observation, ScanReport
from .dglab_connection import DGMultiConnectionManager, RememberedDevice
from .dglab_output import OutputOptions, OPOSSUM, COYOTE3, COYOTE2
from .dglab_patterns import (ChannelProfile, PATTERNS, INTERPOLATIONS, preview_samples,
    move_custom_point, add_custom_point, remove_custom_point, editable_points, make_editable)
from .dglab_audio import import_audio_file
from .dglab_virtual import dg_virtual_address, VIRTUAL_MODELS



class DraggableValue(ttk.Frame):
    """Editable numeric field with a vertical-drag grip (no wheel capture)."""
    def __init__(self, parent, variable, low, high, step=1, onchange=None, width=7):
        super().__init__(parent)
        self.variable = variable
        self.low, self.high, self.step = low, high, step
        self.onchange = onchange
        self.drag_start = None
        self.grip = ttk.Label(self, text='↕', cursor='sb_v_double_arrow', width=2)
        self.grip.pack(side='left')
        self.entry = ttk.Entry(self, textvariable=variable, width=width)
        self.entry.pack(side='left')
        self.grip.bind('<ButtonPress-1>', self._down)
        self.grip.bind('<B1-Motion>', self._move)
        self.grip.bind('<ButtonRelease-1>', self._up)
        self.entry.bind('<KeyRelease>', lambda e: self.onchange() if self.onchange else None)
    def _down(self, event):
        try:
            current = float(self.variable.get().replace(',', '.'))
        except ValueError:
            current = self.low
        self.drag_start = (event.y_root, current)
    def _move(self, event):
        if self.drag_start is None:
            return
        start_y, start_val = self.drag_start
        value = max(self.low, min(self.high, start_val + round((start_y - event.y_root) / 4) * self.step))
        display = str(int(value)) if self.step >= 1 else f'{value:.2f}'.rstrip('0').rstrip('.')
        if display != self.variable.get():
            self.variable.set(display)
            if self.onchange:
                self.onchange()
    def _up(self, event):
        self.drag_start = None


class MainWindow:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("PiShock – Intiface Bridge 0.2.4")
        screen_w, screen_h = root.winfo_screenwidth(), root.winfo_screenheight()
        root.geometry(f"{min(900, max(540, screen_w - 90))}x{min(760, max(380, screen_h - 120))}")
        root.minsize(540, 380)
        try:
            self.settings = load_settings()
        except Exception:
            messagebox.showwarning("Settings", "Invalid local settings; using safe defaults.")
            self.settings = Settings()
        self.service: BridgeService | None = None
        self.probe_events: queue.Queue[str] = queue.Queue()
        self.probe_running = False
        self.ble_scan_events: queue.Queue[tuple] = queue.Queue()
        self.ble_baseline: ScanReport | None = None
        self.ble_scan_running = False
        self.ble_connection_events: queue.Queue[tuple] = queue.Queue()
        self.ble_candidates = []
        self.ble_device_statuses = {}
        self.dg_cards = {}
        self.dg_profile_vars = {}
        self.dg_audio_store = {}
        self.dg_last_frames = {}
        self.dg_output_notes = {}
        self.dg_last_frame_times = {}
        self.dg_edit_jobs = {}
        self.dg_graph_drag = {}
        self.dg_channel_layouts = []
        self.dg_layout_is_wide = None
        self.saved_key = ""
        if sys.platform == "win32":
            try:
                self.saved_key = load_api_key()
            except Exception:
                messagebox.showwarning("Credentials", "Saved Windows credential could not be decrypted.")
        self.vars = {
            "username": tk.StringVar(value=self.settings.username),
            "api_key": tk.StringVar(),
            "user_id": tk.StringVar(value=str(self.settings.user_id or "")),
            "intiface_url": tk.StringVar(value=self.settings.intiface_url),
            "max_shock_percent": tk.StringVar(value=str(self.settings.max_shock_percent)),
            **{key + "_s": tk.StringVar(value=f"{getattr(self.settings, key) / 1000:g}") for key in
               ("max_pulse_ms", "vibration_ms", "beep_ms", "shock_ms",
                "beep_cooldown_ms", "shock_cooldown_ms", "vibration_gap_ms",
                "input_zero_grace_ms", "test_beep_ms")},
            "beep_threshold_percent": tk.StringVar(value=str(self.settings.beep_threshold_percent)),
            "shock_threshold_percent": tk.StringVar(value=str(self.settings.shock_threshold_percent)),
            "dglab_coyote_strength": tk.StringVar(value=str(self.settings.dglab_coyote_strength)),
            "dglab_coyote_frequency": tk.StringVar(value=str(self.settings.dglab_coyote_frequency)),
            "dglab_coyote_waveform": tk.StringVar(value=str(self.settings.dglab_coyote_waveform)),
        }
        self.broker_status = tk.StringVar(value="Disconnected")
        self.intiface_status = tk.StringVar(value="Disconnected")
        self.intiface_probe_status = tk.StringVar(value="Not tested")
        self.last_error = tk.StringVar(value="None")
        self.mode_vars = {m: tk.BooleanVar(value=False) for m in MODES}
        self._selection_uid: str | None = None
        self.ble_autoconnect = tk.BooleanVar(value=self.settings.dglab_auto_connect)
        self.dg_mode_vars = {ch: tk.BooleanVar(value=False) for ch in ('A', 'B')}
        self.ble_connection_status = tk.StringVar(value="Disconnected")
        remembered = []
        for item in self.settings.dglab_remembered_devices:
            try:
                remembered.append(RememberedDevice.parse(item))
            except (ValueError, KeyError, TypeError):
                pass
        self.ble_manager = DGMultiConnectionManager(
            self.ble_connection_events, remembered, self.settings.dglab_auto_connect)
        self.ble_manager.configure_outputs(
            self.settings.dglab_enabled, self.settings.intiface_url, self._dglab_options())
        self._make_gui()
        self._refresh_devices()
        self.ble_manager.start()
        if self.settings.shock_ms < 4000:
            self._append_log(
                f"Saved shock duration = {self.settings.shock_ms/1000:g}s; "
                "new 4s default does not overwrite your existing setting. "
                "Change Shock duration (s) and save if you want a longer duration.")
        self.root.after(100, self._poll_events)
        self.root.protocol("WM_DELETE_WINDOW", self._close)

    def _make_gui(self):
        style = ttk.Style()
        if "vista" in style.theme_names():
            style.theme_use("vista")
        self.root.configure(bg="#f2f4f8")
        # The Overview is intentionally sparse. Configuration and pairing are
        # moved to a second, independently scrollable notebook page.
        self.tabs = ttk.Notebook(self.root)
        self.tabs.pack(fill='both', expand=True)
        self.overview_page = ttk.Frame(self.tabs)
        self.config_page = ttk.Frame(self.tabs)
        self.tabs.add(self.overview_page, text='Overview')
        self.tabs.add(self.config_page, text='Config')
        self._wrap_labels = []
        def scroll_page(tab):
            canvas = tk.Canvas(tab, highlightthickness=0, bd=0, bg='#f2f4f8')
            scrollbar = ttk.Scrollbar(tab, orient='vertical', command=canvas.yview)
            canvas.configure(yscrollcommand=scrollbar.set)
            scrollbar.pack(side='right', fill='y')
            canvas.pack(side='left', fill='both', expand=True)
            content = ttk.Frame(canvas, padding=14)
            win = canvas.create_window((0, 0), window=content, anchor='nw')
            content.bind('<Configure>', lambda e: canvas.configure(scrollregion=canvas.bbox('all')))
            canvas.bind('<Configure>', lambda e: canvas.itemconfigure(win, width=e.width))
            return canvas, content
        self.canvas, outer = scroll_page(self.overview_page)
        self.config_canvas, config_outer = scroll_page(self.config_page)
        self.root.bind_all('<MouseWheel>', self._mousewheel, add='+')
        self.root.bind_all('<Button-4>', self._mousewheel, add='+')
        self.root.bind_all('<Button-5>', self._mousewheel, add='+')
        ttk.Label(outer, text='PiShock – Intiface Bridge', font=('Segoe UI', 19, 'bold')).pack(anchor='w')
        ttk.Label(outer, text='Connected devices  •  Live BLE output  •  Per-channel patterns').pack(anchor='w', pady=(0, 7))
        summary = ttk.LabelFrame(outer, text='Connection overview', padding=9)
        summary.pack(fill='x', pady=(0,8))
        header = ttk.Frame(summary)
        header.pack(fill='x')
        ttk.Label(header, text='PiShock:').pack(side='left')
        ttk.Label(header, textvariable=self.broker_status, foreground='#226145').pack(side='left', padx=(5,16))
        ttk.Label(header, text='Intiface:').pack(side='left')
        ttk.Label(header, textvariable=self.intiface_status, foreground='#226145').pack(side='left', padx=(5,16))
        ttk.Button(header, text='Connect', command=self._connect).pack(side='right', padx=(5,0))
        ttk.Button(header, text='Disconnect', command=self._disconnect).pack(side='right')
        self.ble_glance = tk.StringVar(value='DG-LAB: no remembered controllers')
        ttk.Label(summary, textvariable=self.ble_glance, foreground='#445b70', wraplength=820).pack(anchor='w', pady=(5,2))
        self._update_ble_glance()
        err = ttk.Frame(summary)
        err.pack(fill='x')
        ttk.Label(err, text='Last error:').pack(side='left')
        self.last_error_label = ttk.Label(err, textvariable=self.last_error, foreground='#b82128', wraplength=690)
        self.last_error_label.pack(side='left', padx=7)
        ttk.Button(err, text='Config', command=lambda: self.tabs.select(self.config_page)).pack(side='right')
        ttk.Label(config_outer, text='Configuration', font=('Segoe UI', 16, 'bold')).pack(anchor='w', pady=(0,7))
        api = ttk.LabelFrame(config_outer, text="PiShock & Intiface connections", padding=9)
        api.pack(fill="x")
        for row, (label, key) in enumerate((
            ("PiShock username", "username"), ("API key (blank = saved key)", "api_key"),
            ("User ID (optional)", "user_id"), ("Intiface DEVICE WebSocket", "intiface_url"))):
            ttk.Label(api, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=2)
            entry = ttk.Entry(api, textvariable=self.vars[key], show="•" if key == "api_key" else "")
            entry.grid(row=row, column=1, sticky="ew", pady=2)
            if key == "api_key" and self.saved_key:
                ttk.Label(api, text="Encrypted key saved", foreground="#31714e").grid(row=row, column=2, padx=6)
        api.columnconfigure(1, weight=1)
        bar = ttk.Frame(api)
        bar.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(8, 2))
        ttk.Button(bar, text="Save settings", command=self._save).pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="Connect", command=self._connect).pack(side="left", padx=3)
        ttk.Button(bar, text="Disconnect", command=self._disconnect).pack(side="left", padx=3)
        ttk.Button(bar, text="Forget saved key", command=self._forget_key).pack(side="left", padx=3)
        ttk.Button(api, text="Test Intiface (no PiShock)", command=self._probe_intiface).grid(
            row=5, column=0, sticky="w", pady=(3, 6))
        ttk.Label(api, textvariable=self.intiface_probe_status, wraplength=510).grid(
            row=5, column=1, columnspan=2, sticky="w")

        dev = ttk.LabelFrame(config_outer, text="Physical shockers & independent virtual modes", padding=9)
        dev.pack(fill="both", expand=False, pady=(9, 0))
        self.tree = ttk.Treeview(dev, columns=("hub", "id", "modes"), show="headings", height=4, selectmode="browse")
        for column, text, width in (("hub", "Hub / shocker", 260), ("id", "IDs", 100), ("modes", "Virtual devices", 310)):
            self.tree.heading(column, text=text)
            self.tree.column(column, width=width, minwidth=65, stretch=column != "id")
        self.tree.pack(fill="x")
        self.tree.bind("<<TreeviewSelect>>", self._select_device)
        actions = ttk.Frame(dev)
        actions.pack(fill="x", pady=(6, 0))
        ttk.Button(actions, text="Add IDs manually", command=self._manual_add).pack(side="left", padx=(0, 6))
        ttk.Button(actions, text="Remove selected", command=self._remove_device).pack(side="left", padx=(0, 6))
        ttk.Button(actions, text="Copy virtual device map", command=self._copy_device_map).pack(side="left", padx=(0, 6))
        ttk.Button(actions, text="Test beep (selected ID)", command=self._test_selected_beep).pack(side="left", padx=(0,6))
        ttk.Button(actions, text="Test vibration (selected ID)", command=self._test_selected_vibration).pack(side="left")
        dev_hint = ttk.Label(dev, text="Select a shocker, then enable which Intiface devices it should expose.")
        dev_hint.pack(anchor="w", pady=(6, 2))
        self._wrap_labels.append(dev_hint)
        toggles = ttk.Frame(dev)
        toggles.pack(anchor="w")
        for mode in MODES:
            ttk.Checkbutton(toggles, text=f"Expose {mode.title()}", variable=self.mode_vars[mode],
                            command=lambda m=mode: self._toggle_mode(m)).pack(side="left", padx=(0, 15))
        dev_type = ttk.Label(dev, text="Virtual identities in Intiface: Vibration = Hush, Beep = Lush, Shock = Domi. These are compatibility labels, not real Lovense devices.",
                             foreground="#6a6073")
        dev_type.pack(anchor="w", pady=(4, 0))
        self._wrap_labels.append(dev_type)
        self.device_map = tk.StringVar(value="Select a physical shocker to see its three stable virtual addresses.")
        ttk.Label(dev, textvariable=self.device_map, foreground="#514e70", justify="left").pack(anchor="w", pady=(4, 0))

        safety = ttk.LabelFrame(config_outer, text="Output limits", padding=9)
        safety.pack(fill="x", pady=(9, 0))
        settings_row = ttk.Frame(safety)
        settings_row.pack(fill="x")
        for idx, (label, key) in enumerate((
            ("Max shock %", "max_shock_percent"),
            ("Max duration (s)", "max_pulse_ms_s"),
            ("Vib pulse (s)", "vibration_ms_s"),
            ("Beep pulse (s)", "beep_ms_s"),
            ("Shock duration (s)", "shock_ms_s"),
            ("Test beep (s)", "test_beep_ms_s"),
            ("Beep cooldown (s)", "beep_cooldown_ms_s"),
            ("Vib cooldown (s)", "vibration_gap_ms_s"),
            ("Shock cooldown (s)", "shock_cooldown_ms_s"),
            ("Beep trigger %", "beep_threshold_percent"),
            ("Shock trigger %", "shock_threshold_percent"),
            ("Input grace (s)", "input_zero_grace_ms_s"),
        )):
            frame = ttk.Frame(settings_row)
            frame.grid(row=idx // 3, column=idx % 3, sticky="ew", padx=3, pady=2)
            ttk.Label(frame, text=label).pack(anchor="w")
            ttk.Entry(frame, width=10, textvariable=self.vars[key]).pack(fill="x")
            settings_row.columnconfigure(idx % 3, weight=1)
        safety_hint = ttk.Label(safety, text=(
            "Vibration: latest nonzero input, jitter-tolerant, rate-limited; repeats only while fresh "
            "input is received. Beep: triggers at or above threshold after its cooldown. "
            "Shock: sends the full configured duration once per accepted trigger. Slider zero/jitter does not shorten it; "
            "Shock cooldown defaults to 1s and accepts 0s; it starts after the preceding duration. "
            "No automatic PiShock STOP is sent on slider release, mode change, disconnect, or error. "
            "Exposure settings persist; settings already saved are preserved."))
        safety_hint.pack(anchor="w", pady=(6, 5))
        self._wrap_labels.append(safety_hint)

        dashboard = ttk.LabelFrame(outer, text="DG-LAB  |  DEVICE & CHANNEL DASHBOARD", padding=10)
        dashboard.pack(fill="x", pady=(13, 0))
        self.dg_dashboard = ttk.Frame(dashboard)
        self.dg_dashboard.pack(fill="x")
        self.dg_dashboard.bind('<Configure>', self._layout_dg_columns, add='+')
        self.dg_dashboard_hint = ttk.Label(dashboard, text=(
            "Waveforms show the 25 ms intensity envelope, not the physical electrical carrier. "
            "Drag orange points on Sine or other presets to turn them into editable Custom curves. "
            "Choose Step, Linear, or Sine interpolation. TX means a BLE write succeeded, not hardware output."),
            foreground="#526078")
        self.dg_dashboard_hint.pack(anchor="w", pady=(7, 0))
        self._wrap_labels.append(self.dg_dashboard_hint)

        ble = ttk.LabelFrame(config_outer, text="DG-LAB  |  BLUETOOTH PAIRING & CONNECTIONS", padding=9)
        ble.pack(fill="x", pady=(9, 0))
        scan_buttons = ttk.Frame(ble)
        scan_buttons.pack(anchor="w")
        ttk.Button(scan_buttons, text="Scan DG-LAB (7 s)",
                   command=self._scan_dglab).pack(side="left", padx=(0, 8))
        ttk.Button(scan_buttons, text="1. Scan baseline (DG-LAB OFF)",
                   command=lambda: self._scan_dglab("baseline")).pack(side="left", padx=(0, 8))
        ttk.Button(scan_buttons, text="2. Compare (DG-LAB ON)",
                   command=lambda: self._scan_dglab("compare")).pack(side="left")
        ble_note = ttk.Label(ble, text=(
            "To add a controller: enable discovery once, scan, select it, and click Remember & connect. "
            "The app then reconnects to each remembered device on launch. Newer Coyote 3.0 firmware "
            "may also require a Windows Bluetooth bond. Configure separate A/B outputs in the device dashboard above. "
            "Only one app can hold the Bluetooth link. Coyote 2.0 output remains unsupported."))
        ble_note.pack(anchor="w", pady=(4, 0))
        self._wrap_labels.append(ble_note)
        self.ble_scan_status = tk.StringVar(value="Not scanned")
        ble_status_label = ttk.Label(ble, textvariable=self.ble_scan_status, wraplength=760, justify="left")
        ble_status_label.pack(anchor="w", pady=(2, 0))
        self._wrap_labels.append(ble_status_label)
        ble_pair = ttk.Frame(ble)
        ble_pair.pack(fill="x", pady=(5, 2))
        ttk.Label(ble_pair, text="Discovered:").pack(side="left", padx=(0, 6))
        self.ble_choice = ttk.Combobox(ble_pair, state="readonly", width=46, values=[])
        self.ble_choice.pack(side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Button(ble_pair, text="Remember & connect", command=self._pair_selected_ble).pack(side="left")
        saved_row = ttk.Frame(ble)
        saved_row.pack(fill="x", pady=(4, 2))
        ttk.Label(saved_row, text="Remembered:").pack(side="left", padx=(0, 6))
        self.ble_saved_choice = ttk.Combobox(saved_row, state="readonly", width=46, values=[])
        self.ble_saved_choice.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.ble_saved_choice.bind('<<ComboboxSelected>>', self._select_dg_saved)
        ttk.Button(saved_row, text="Reconnect selected", command=self._reconnect_ble).pack(side="left", padx=4)
        ttk.Button(saved_row, text="Forget selected", command=self._forget_ble).pack(side="left", padx=4)
        self._refresh_ble_saved()
        ble_actions = ttk.Frame(ble)
        ble_actions.pack(fill="x", pady=(4, 2))
        ttk.Checkbutton(ble_actions, text="Auto-reconnect all remembered devices",
                        variable=self.ble_autoconnect, command=self._set_ble_autoconnect).pack(side="left", padx=(0, 8))
        ttk.Button(ble_actions, text="Reconnect all", command=self._reconnect_ble_all).pack(side="left", padx=4)
        ttk.Label(ble, textvariable=self.ble_connection_status, wraplength=760, justify="left").pack(anchor="w", pady=(4, 0))
        self.dg_virtual_map = tk.StringVar(value="Select a remembered DG-LAB controller")
        self._rebuild_dg_dashboard()
        self._select_dg_saved()

        logs = ttk.LabelFrame(outer, text="Connection and command log (no credentials)", padding=8)
        logs.pack(fill="both", expand=True, pady=(9, 0))
        log_actions = ttk.Frame(logs)
        log_actions.pack(fill="x", pady=(0, 6))
        ttk.Button(log_actions, text="Open log folder", command=self._open_log_folder).pack(side="left", padx=(0, 7))
        ttk.Button(log_actions, text="Copy last error", command=self._copy_error).pack(side="left")
        log_area = ttk.Frame(logs)
        log_area.pack(fill="both", expand=True)
        log_scroll = ttk.Scrollbar(log_area, orient="vertical")
        self.log = tk.Text(log_area, height=8, wrap="word", state="disabled", font=("Consolas", 9),
                           yscrollcommand=log_scroll.set)
        log_scroll.configure(command=self.log.yview)
        log_scroll.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)
        self._append_log(f"Log file: {config_directory() / 'bridge.log'}")

    def _update_ble_glance(self):
        """Short status line visible without scrolling to the Bluetooth list."""
        remembered = [manager.remembered for manager in self.ble_manager.managers.values()
                      if manager.remembered is not None]
        labels = []
        for device in remembered:
            address = device.address.upper().replace("-", ":")
            state = str(self.ble_device_statuses.get(address, "Disconnected"))
            short = f"{device.label} [{state}]"
            latest = self.dg_last_frames.get(address)
            if (state == 'Connected' and latest and
                    time.monotonic() - self.dg_last_frame_times.get(address, 0) < 2):
                short += '  ' + ', '.join(
                    f"CH {1 if ch == 'A' else 2}: {latest[ch]['level']}% TX"
                    for ch in ('A', 'B')
                    if self.settings.dglab_enabled.get(address, {}).get(ch, False))
            labels.append(short)
        self.ble_glance.set("DG-LAB: " + ("  |  ".join(labels[:4]) if labels else "no remembered controllers"))

    def _mousewheel(self, event):
        if event.widget.winfo_toplevel() != self.root:
            return
        if isinstance(event.widget, (tk.Text, ttk.Treeview)):
            return  # Those widgets have their own scrolling and scrollbars.
        if getattr(event, "num", 0) == 4:
            steps = -3
        elif getattr(event, "num", 0) == 5:
            steps = 3
        else:
            steps = -3 if event.delta > 0 else 3
        current = self.config_canvas if self.tabs.select() == str(self.config_page) else self.canvas
        current.yview_scroll(steps, "units")
        return "break"

    def _open_log_folder(self):
        folder = config_directory()
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if sys.platform == "win32":
                os.startfile(str(folder))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except Exception:
            messagebox.showerror("Open log folder", f"Open this folder manually:\n{folder}")

    def _probe_intiface(self):
        """Purely local device-WebSocket probe; never touches physical shockers."""
        if self.probe_running:
            return
        url = self.vars["intiface_url"].get().strip()
        try:
            Settings(intiface_url=url).validate()
        except ValueError as exc:
            messagebox.showerror("Intiface URL", str(exc))
            return
        self.probe_running = True
        self.intiface_probe_status.set("Testing Device WebSocket... (no PiShock commands)")
        self._append_log("Intiface-only probe started; no PiShock commands will be sent")

        def worker():
            result = asyncio.run(probe_intiface(url))
            self.probe_events.put(result)

        threading.Thread(target=worker, daemon=True, name="IntifaceProbe").start()

    def _copy_error(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.last_error.get())

    def _append_log(self, message: str):
        time = dt.datetime.now().strftime("%H:%M:%S")
        record = f"[{time}] {message}\n"
        self.log.configure(state="normal")
        self.log.insert("end", record)
        lines = int(self.log.index("end-1c").split(".")[0])
        if lines > 250:
            self.log.delete("1.0", f"{lines-250}.0")
        self.log.see("end")
        self.log.configure(state="disabled")
        try:
            logpath = config_directory() / "bridge.log"
            logpath.parent.mkdir(exist_ok=True, parents=True)
            if logpath.exists() and logpath.stat().st_size > 1_000_000:
                logpath.replace(logpath.with_suffix(".old.log"))
            with logpath.open("a", encoding="utf-8") as f:
                f.write(record)
        except OSError:
            pass

    def _parse_settings(self) -> bool:
        try:
            s = self.settings
            s.username = self.vars["username"].get().strip()
            s.user_id = int(self.vars["user_id"].get().strip() or "0")
            s.intiface_url = self.vars["intiface_url"].get().strip()
            for key in ("max_shock_percent", "beep_threshold_percent", "shock_threshold_percent"):
                setattr(s, key, int(self.vars[key].get()))
            for key in ("max_pulse_ms", "vibration_ms", "beep_ms", "shock_ms",
                        "test_beep_ms", "beep_cooldown_ms", "shock_cooldown_ms",
                        "vibration_gap_ms", "input_zero_grace_ms"):
                value = float(self.vars[key + "_s"].get().replace(",", "."))
                setattr(s, key, round(value * 1000))
            for key in ('dglab_coyote_strength', 'dglab_coyote_frequency', 'dglab_coyote_waveform'):
                setattr(s, key, int(self.vars[key].get()))
            s.validate()
            return True
        except (ValueError, TypeError) as exc:
            messagebox.showerror("Invalid settings", str(exc))
            return False

    def _save(self):
        if not self._parse_settings():
            return False
        if self.vars["api_key"].get().strip():
            if sys.platform != "win32":
                self._append_log("API key kept in memory only on this OS (Windows DPAPI unavailable)")
            else:
                try:
                    store_api_key(self.vars["api_key"].get().strip())
                    self.saved_key = self.vars["api_key"].get().strip()
                    self.vars["api_key"].set("")
                except Exception:
                    messagebox.showerror("Credential storage", "Windows encryption of API key failed")
                    return False
        try:
            save_settings(self.settings)
        except OSError:
            messagebox.showerror("Save failed", "Could not write settings")
            return False
        if self.service:
            self.service.update_settings()
        self.ble_manager.configure_outputs(
            self.settings.dglab_enabled, self.settings.intiface_url, self._dglab_options())
        self._append_log("Non-secret settings saved")
        return True

    def _connect(self):
        if self.service and self.service.thread and self.service.thread.is_alive():
            self._append_log("Already running; disconnect to change broker credentials")
            return
        if not self._parse_settings():
            return
        key = self.vars["api_key"].get().strip() or self.saved_key
        if not self.settings.username or not key:
            messagebox.showwarning("Missing credentials", "Enter your PiShock username and API key")
            return
        if not self._save():
            return
        self.last_error.set("None")
        self.service = BridgeService(self.settings, key)
        self.service.start()
        self._append_log("Bridge started. Intiface mode connections require broker PONG.")

    def _disconnect(self):
        if self.service:
            self.service.stop()
            self.service = None
        self.broker_status.set("Disconnected")
        self.intiface_status.set("Disconnected")
        self._refresh_devices()
        self._append_log("Bridge disconnected; no automatic PiShock STOP dispatched")

    def _forget_key(self):
        clear_api_key()
        self.saved_key = ""
        self.vars["api_key"].set("")
        self._append_log("Stored credential deleted")

    def _editing_device_allowed(self) -> bool:
        if self.service and self.service.thread and self.service.thread.is_alive():
            msg = "Disconnect the bridge before changing IDs. This prevents commands being routed to old IDs."
            self.last_error.set(msg)
            self._append_log(msg)
            return False
        return True

    def _manual_add(self):
        if not self._editing_device_allowed():
            return
        client = simpledialog.askinteger("Hub ID", "PiShock hub clientId:", parent=self.root, minvalue=1)
        if client is None:
            return
        shocker = simpledialog.askinteger("Shocker ID", "PiShock shockerId:", parent=self.root, minvalue=1)
        if shocker is None:
            return
        name = simpledialog.askstring("Device name", "Device label (optional):", parent=self.root) or f"Shocker {shocker}"
        d = Shocker(client, shocker, name[:80])
        if not any(x.uid == d.uid for x in self.settings.devices):
            self.settings.devices.append(d)
        self._refresh_devices()
        self._append_log(f"Manual device added: {d.name} ({d.uid})")
        self._save()

    def _remove_device(self):
        if not self._editing_device_allowed():
            return
        uid = self._selection_uid
        if not uid:
            return
        self.settings.devices = [d for d in self.settings.devices if d.uid != uid]
        for m in MODES:
            self.settings.set_enabled(uid, m, False)
        self._refresh_devices()
        self._save()

    def _refresh_devices(self):
        previous = self._selection_uid
        for node in self.tree.get_children():
            self.tree.delete(node)
        for d in self.settings.devices:
            active = ", ".join(m.title() for m in MODES if self.settings.is_enabled(d.uid, m)) or "None"
            self.tree.insert("", "end", iid=d.uid, values=(f"{d.hub_name} / {d.name}", d.uid,
                                                          active + (" (paused)" if d.paused else "")))
        ids = list(self.tree.get_children())
        selection = previous if previous in ids else (ids[0] if ids else None)
        if selection:
            self.tree.selection_set(selection)
        self._select_device()

    def _select_device(self, _event=None):
        selected = self.tree.selection()
        self._selection_uid = selected[0] if selected else None
        for m in MODES:
            self.mode_vars[m].set(bool(self._selection_uid and self.settings.is_enabled(self._selection_uid, m)))
        d = next((x for x in self.settings.devices if x.uid == self._selection_uid), None)
        if d:
            self.device_map.set("Virtual addresses (identify/rename in Intiface): " + "   ".join(
                f"{m} ({MODE_MODELS[m][1]}): {virtual_address(d,m)}" for m in MODES))
        else:
            self.device_map.set("Select a physical shocker to see its three stable virtual addresses.")

    def _test_selected_beep(self):
        uid = self._selection_uid
        if not uid or not self.service or not self.service.broker or not self.service.broker.connected:
            msg = "Select a configured shocker and connect to PiShock to test its numeric ID."
            self.last_error.set(msg)
            self._append_log(msg)
            return
        self._append_log(f"Test beep requested for {uid}; ACK does not confirm the hardware beeped")
        self.service.test_selected_beep(uid)

    def _test_selected_vibration(self):
        uid = self._selection_uid
        if not uid or not self.service or not self.service.broker or not self.service.broker.connected:
            self._append_log("TEST VIBRATION: Select a shocker and connect first")
            return
        self._append_log(f"Test vibration requested for {uid}; broker ACK does not confirm physical output")
        self.service.test_selected_vibration(uid)

    def _copy_device_map(self):
        rows = ["Virtual device address map — use Intiface device details to rename each virtual device:"]
        for d in self.settings.devices:
            for mode in MODES:
                rows.append(f"{d.hub_name} / {d.name} ({d.uid}) / {mode} ({MODE_MODELS[mode][1]}): {virtual_address(d, mode)} "
                            f"[{'EXPOSED' if self.settings.is_enabled(d.uid, mode) else 'off'}]")
        if not self.settings.devices:
            rows.append("No configured physical shockers")
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(rows))
        self._append_log("Virtual device address map copied (no credentials)")

    def _toggle_mode(self, mode: str):
        uid = self._selection_uid
        if not uid:
            self.mode_vars[mode].set(False)
            return
        enabled = bool(self.mode_vars[mode].get())
        self.settings.set_enabled(uid, mode, enabled)
        if mode == "shock":
            self._append_log(f"Shock {'exposed' if enabled else 'hidden'} for {uid}; setting will persist; short-pulse limit remains enforced")
        self._refresh_devices()
        self._save()

    def _dglab_options(self):
        """Separate A/B profiles for every remembered device; old global settings migrate."""
        options = {}
        for address, device in self.ble_manager.devices.items() if hasattr(self, 'ble_manager') else []:
            profiles = {}
            for ch in ('A', 'B'):
                profiles[ch] = self._profile_for(address, ch)
            options[address] = OutputOptions(self.settings.dglab_coyote_strength,
                self.settings.dglab_coyote_frequency, self.settings.dglab_coyote_waveform,
                profiles=profiles)
        return options

    def _profile_for(self, address: str, channel: str) -> ChannelProfile:
        saved = self.settings.dglab_patterns.get(address, {}).get(channel)
        if saved:
            return ChannelProfile.parse(saved)
        device = self.ble_manager.devices.get(address) if hasattr(self, 'ble_manager') else None
        if device and device.kind == COYOTE3:
            return ChannelProfile(amplitude=self.settings.dglab_coyote_waveform,
                frequency=self.settings.dglab_coyote_frequency,
                strength=self.settings.dglab_coyote_strength)
        return ChannelProfile()

    def _draw_dg_preview(self, address: str, channel: str, profile: ChannelProfile | None = None):
        key = (address, channel)
        card = self.dg_cards.get(key)
        if not card:
            return
        widget = card['graph']
        if profile is None:
            try:
                profile = self._parse_dg_profile(address, channel)
            except (ValueError, TypeError, KeyError):
                profile = self._profile_for(address, channel)
        values = preview_samples(profile, 500 if profile.pattern == 'Audio Clip' else 100)
        if 'audio' in card:
            card['audio'].set(
                f"Audio: {profile.audio_name} · {profile.duration_seconds():g}s · 25ms slots · looping while > 0"
                if profile.pattern == 'Audio Clip' else
                'Drag orange dots to shape this curve. Presets become Custom when edited.')
        width, height, pad = max(320, widget.winfo_width()), 98, 12
        widget.delete('all')
        widget.create_rectangle(1, 1, width-1, height-1, fill='#f4f8fd', outline='#d2deee')
        for y in (pad, height//2, height-pad):
            widget.create_line(pad, y, width-pad, y, fill='#dce5f0', dash=(3,4))
        coords = []
        for i, v in enumerate(values):
            coords.extend((pad + (width-2*pad)*i/(len(values)-1),
                           height-pad-(height-2*pad)*v/100))
        widget.create_line(*coords, fill='#246eb4', width=2, smooth=False)
        if profile.pattern != 'Audio Clip':
            vals = editable_points(profile)
            for i, v in enumerate(vals):
                x = pad + (width - 2*pad) * i / len(vals)
                y = height-pad-(height-2*pad)*profile.amplitude*v/10000
                widget.create_oval(x-4, y-4, x+4, y+4, fill='#fa8b33', outline='#7f3c15')
        frame = self.dg_last_frames.get(address)
        if frame:
            duration = profile.duration_seconds()
            pos = (((frame['packet_count']-1) * .1) % duration) / duration
            x = pad + (width-2*pad)*pos
            widget.create_line(x, pad, x, height-pad, fill='#e57b25', width=2, tags='playhead')

    def _preview_dg_edit(self, address: str, channel: str):
        try:
            profile = self._parse_dg_profile(address, channel)
        except (ValueError, TypeError):
            return  # The user may be halfway through typing a decimal.
        self._draw_dg_preview(address, channel, profile)
        self._schedule_dg_commit(address, channel)

    def _parse_dg_profile(self, address: str, channel: str) -> ChannelProfile:
        values = self.dg_profile_vars[(address, channel)]
        profile = ChannelProfile(pattern=values['pattern'].get(),
            amplitude=int(values['amplitude'].get()),
            period=float(values['period'].get().replace(',', '.')),
            frequency=int(values['frequency'].get()),
            strength=int(values['strength'].get()),
            custom=values['custom'].get(), interpolation=values['interpolation'].get(),
            audio_data=self.dg_audio_store.get((address, channel), ('',''))[0],
            audio_name=self.dg_audio_store.get((address, channel), ('',''))[1])
        profile.validate()
        return profile

    def _schedule_dg_commit(self, address: str, channel: str):
        """Coalesce interactive edits; never dispatch an extra BLE packet.

        The existing driver reads updated options in its next regular 100ms frame.
        Invalid half-typed values stay local to the entry and are not saved.
        """
        key = (address, channel)
        old = self.dg_edit_jobs.pop(key, None)
        if old is not None:
            self.root.after_cancel(old)
        self.dg_edit_jobs[key] = self.root.after(300,
            lambda a=address, c=channel: self._commit_dg_profile(a, c))

    def _commit_dg_profile(self, address: str, channel: str):
        self.dg_edit_jobs.pop((address, channel), None)
        try:
            profile = self._parse_dg_profile(address, channel)
        except (ValueError, TypeError):
            return
        payload = profile.serialize()
        if self.settings.dglab_patterns.get(address, {}).get(channel) == payload:
            return
        self.settings.dglab_patterns.setdefault(address, {})[channel] = payload
        try:
            save_settings(self.settings)
            self.ble_manager.configure_outputs(self.settings.dglab_enabled,
                self.settings.intiface_url, self._dglab_options())
        except (ValueError, OSError) as exc:
            self.last_error.set(f'DG-LAB pattern save failed: {exc}')

    def _graph_edit(self, event, address: str, channel: str, action: str):
        """Directly edit a Custom graph or convert a chosen preset to Custom on first drag.

        The conversion samples the *same* envelope used by the BLE writer;
        no output command is emitted by canvas interaction itself.
        """
        key = (address, channel)
        entries = self.dg_profile_vars.get(key)
        if not entries or entries['pattern'].get() == 'Audio Clip':
            return  # A full audio clip cannot be represented faithfully by 32 points.
        if action == 'up':
            self.dg_graph_drag.pop(key, None)
            return
        try:
            profile = self._parse_dg_profile(address, channel)
        except (TypeError, ValueError):
            return
        if profile.pattern != 'Custom':
            profile = make_editable(profile)
            entries['custom'].set(profile.custom)
            entries['interpolation'].set(profile.interpolation)
            entries['pattern'].set('Custom')
        values = profile.custom_values()
        widget = self.dg_cards[key]['graph']
        width, height, pad = max(320, widget.winfo_width()), 98, 12
        x = max(pad, min(width-pad, event.x))
        y = max(pad, min(height-pad, event.y))
        amount = 100 * (height-pad-y) / (height-2*pad)
        amplitude = max(1, profile.amplitude)
        amount *= 100 / amplitude
        index = min(len(values)-1, int((x-pad)/(width-2*pad)*len(values)))
        if action == 'down':
            self.dg_graph_drag[key] = index
        elif action == 'move':
            index = self.dg_graph_drag.get(key, index)
        elif action == 'insert':
            try:
                values = add_custom_point(values, round((x-pad)/(width-2*pad)*len(values)), amount)
            except ValueError:
                return
        elif action == 'remove':
            try:
                values = remove_custom_point(values, index)
            except ValueError:
                return
        if action in ('down', 'move'):
            values = move_custom_point(values, index, amount)
        entries['custom'].set(','.join(str(v) for v in values))
        self._preview_dg_edit(address, channel)

    def _select_dg_interpolation(self, address: str, channel: str):
        """Changing interpolation on a preset converts it into editable points."""
        key = (address, channel)
        entries = self.dg_profile_vars[key]
        if entries['pattern'].get() == 'Audio Clip':
            return
        if entries['pattern'].get() != 'Custom':
            try:
                profile = make_editable(self._parse_dg_profile(address, channel))
            except (TypeError, ValueError):
                return
            entries['custom'].set(profile.custom)
            entries['pattern'].set('Custom')
        self._preview_dg_edit(address, channel)

    def _select_dg_pattern(self, address: str, channel: str):
        entries = self.dg_profile_vars[(address, channel)]
        name = entries['pattern'].get()
        if name in ('Sine', 'Breathing', 'Triangle'):
            entries['interpolation'].set('Sine')
        elif name == 'Ramp':
            entries['interpolation'].set('Linear')
        self._preview_dg_edit(address, channel)

    def _apply_dg_profile(self, address: str, channel: str):
        """Compatibility shim: old code/tests can still explicitly request a save."""
        self._commit_dg_profile(address, channel)

    def _export_dg_profile(self, address: str, channel: str):
        try:
            profile = self._parse_dg_profile(address, channel)
        except (ValueError, TypeError) as exc:
            messagebox.showerror('Invalid pattern', str(exc)); return
        filename = filedialog.asksaveasfilename(parent=self.root, title='Export DG-LAB envelope',
            defaultextension='.json', filetypes=[('JSON waveform', '*.json')])
        if filename:
            try:
                Path(filename).write_text(json.dumps({'format':'pishock-dglab-envelope-v1',
                    'profile':profile.serialize()}, indent=2), encoding='utf-8')
            except OSError as exc:
                messagebox.showerror('Export failed', str(exc))

    def _import_dg_profile(self, address: str, channel: str):
        filename = filedialog.askopenfilename(parent=self.root, title='Import DG-LAB envelope',
            filetypes=[('JSON waveform', '*.json')])
        if not filename:
            return
        try:
            payload = json.loads(Path(filename).read_text(encoding='utf-8'))
            if payload.get('format') != 'pishock-dglab-envelope-v1':
                raise ValueError('Only the bridge native JSON envelope format is supported')
            profile = ChannelProfile.parse(payload['profile'])
        except (ValueError, KeyError, TypeError, OSError) as exc:
            messagebox.showerror('Import failed', str(exc)); return
        entries = self.dg_profile_vars[(address, channel)]
        self.dg_audio_store[(address, channel)] = (profile.audio_data, profile.audio_name)
        for name in ('pattern','amplitude','period','frequency','strength','custom','interpolation'):
            entries[name].set(str(getattr(profile, name)))
        self._preview_dg_edit(address, channel)

    def _import_dg_audio(self, address: str, channel: str):
        filename = filedialog.askopenfilename(parent=self.root,
            title='Import audio as 25ms intensity envelope',
            filetypes=[('Audio patterns', '*.mp3 *.wav *.flac *.ogg'), ('All files', '*.*')])
        if not filename:
            return
        entries = self.dg_profile_vars[(address, channel)]
        try:
            base = ChannelProfile(pattern='Steady', amplitude=int(entries['amplitude'].get()),
                period=float(entries['period'].get().replace(',', '.')),
                frequency=int(entries['frequency'].get()), strength=int(entries['strength'].get()),
                custom=entries['custom'].get(), interpolation=entries['interpolation'].get())
            profile = import_audio_file(filename, base)
        except Exception as exc:
            messagebox.showerror('Audio import failed', str(exc)); return
        self.dg_audio_store[(address, channel)] = (profile.audio_data, profile.audio_name)
        entries['pattern'].set('Audio Clip')
        self._append_log(f'DG-LAB audio imported for {address}/{channel}: '
                         f'{profile.audio_name} ({profile.duration_seconds():g}s, {len(profile.audio_values())} samples)')
        self._preview_dg_edit(address, channel)

    def _toggle_dg_card(self, address: str, channel: str):
        enabled = self.dg_cards[(address, channel)]['enabled'].get()
        self.settings.dglab_enabled.setdefault(address, {})[channel] = enabled
        self._append_log(f'DG-LAB {address} channel {channel}: expose={enabled}')
        self._save()
        self._refresh_dg_card_statuses()

    def _refresh_dg_card_statuses(self):
        for (address, channel), card in self.dg_cards.items():
            device = self.ble_manager.devices.get(address)
            state = self.ble_device_statuses.get(address, 'Disconnected')
            if device:
                card['connection'].set(f'{device.label}  [{state}]')
            frame = self.dg_last_frames.get(address)
            if not card['enabled'].get():
                card['live'].set('Not exposed to Intiface')
            elif state != 'Connected':
                card['live'].set('No BLE output — disconnected')
            elif self.dg_output_notes.get(address, '').startswith('BLE writer ended'):
                card['live'].set(self.dg_output_notes[address])
            elif frame and time.monotonic() - self.dg_last_frame_times.get(address, 0) <= 2:
                entry = frame[channel]
                amps = entry['samples']
                card['live'].set(f"BLE TX: {entry['level']}% input  •  samples {min(amps)}–{max(amps)}%  •  packet #{frame['packet_count']}")
            elif frame:
                card['live'].set('No recent BLE writes — last packet is stale')
            else:
                card['live'].set(self.dg_output_notes.get(address, 'Connected · waiting for first BLE write'))

    def _rebuild_dg_dashboard(self):
        if not hasattr(self, 'dg_dashboard'):
            return
        for job in self.dg_edit_jobs.values():
            self.root.after_cancel(job)
        self.dg_edit_jobs.clear()
        for child in self.dg_dashboard.winfo_children():
            child.destroy()
        self.dg_cards = {}
        self.dg_profile_vars = {}
        self.dg_audio_store = {}
        self.dg_graph_drag.clear()
        self.dg_channel_layouts = []
        self.dg_layout_is_wide = None
        devices = list(self.ble_manager.devices.items())
        if not devices:
            ttk.Label(self.dg_dashboard, text='No remembered DG-LAB devices. Pair one below to show its channels here.',
                      foreground='#566276').pack(anchor='w', pady=8)
            return
        for address, device in devices:
            card = ttk.LabelFrame(self.dg_dashboard, text=f'{device.label}   |   {device.kind}', padding=8)
            card.pack(fill='x', pady=(6, 8))
            head = ttk.Frame(card)
            head.pack(fill='x', pady=(0, 3))
            conn = tk.StringVar(value=f'{device.label}  [Disconnected]')
            ttk.Label(head, textvariable=conn, font=('Segoe UI', 10, 'bold')).pack(side='left')
            if device.kind not in (OPOSSUM, COYOTE3):
                ttk.Label(card, text='Bluetooth only · output for this protocol version not implemented.').pack(anchor='w')
                continue
            channels = ttk.Frame(card)
            channels.pack(fill='x')
            lanes = {}
            for channel in ('A', 'B'):
                lane = ttk.LabelFrame(channels, text=f'CHANNEL {1 if channel == "A" else 2} · {channel}', padding=8)
                lane.grid(row=0 if channel == 'A' else 1, column=0, sticky='nsew', padx=3, pady=4)
                lanes[channel] = lane
                line = ttk.Frame(lane)
                line.pack(fill='x')
                enabled = tk.BooleanVar(value=self.settings.dglab_enabled.get(address, {}).get(channel, False))
                ttk.Checkbutton(line, text='Expose to Intiface', variable=enabled,
                    command=lambda a=address, c=channel: self._toggle_dg_card(a, c)).pack(side='left')
                status = tk.StringVar(value='Waiting for BLE write')
                ttk.Label(lane, textvariable=status, foreground='#12626a',
                          wraplength=340).pack(anchor='w', pady=(3, 0))
                graph = tk.Canvas(lane, width=320, height=98, highlightthickness=0)
                graph.pack(fill='x', pady=3)
                graph.bind('<Configure>', lambda e,a=address,c=channel: self._draw_dg_preview(a,c))
                graph.bind('<Button-1>', lambda e,a=address,c=channel: self._graph_edit(e,a,c,'down'))
                graph.bind('<B1-Motion>', lambda e,a=address,c=channel: self._graph_edit(e,a,c,'move'))
                graph.bind('<ButtonRelease-1>', lambda e,a=address,c=channel: self._graph_edit(e,a,c,'up'))
                graph.bind('<Double-Button-1>', lambda e,a=address,c=channel: self._graph_edit(e,a,c,'insert'))
                graph.bind('<Button-3>', lambda e,a=address,c=channel: self._graph_edit(e,a,c,'remove'))
                profile = self._profile_for(address, channel)
                entries = {'pattern':tk.StringVar(value=profile.pattern),
                           'amplitude':tk.StringVar(value=str(profile.amplitude)),
                           'period':tk.StringVar(value=f'{profile.period:g}'),
                           'frequency':tk.StringVar(value=str(profile.frequency)),
                           'strength':tk.StringVar(value=str(profile.strength)),
                           'custom':tk.StringVar(value=profile.custom),
                           'interpolation':tk.StringVar(value=profile.interpolation)}
                self.dg_profile_vars[(address, channel)] = entries
                self.dg_audio_store[(address, channel)] = (profile.audio_data, profile.audio_name)
                ctrls = ttk.Frame(lane)
                ctrls.pack(fill='x')
                def field(col, label, key, width=7):
                    frame = ttk.Frame(ctrls)
                    frame.grid(row=col // 2, column=col % 2, sticky='w', padx=(0, 9), pady=(0, 4))
                    ttk.Label(frame, text=label).pack(anchor='w')
                    if key == 'pattern':
                        entry = ttk.Combobox(frame, values=PATTERNS, textvariable=entries[key],
                                             state='readonly', width=11)
                        entry.bind('<<ComboboxSelected>>', lambda e, a=address, c=channel: self._select_dg_pattern(a,c))
                    else:
                        bounds = {'amplitude':(0,100,1), 'period':(.2,10,.1),
                                  'frequency':(10,240,1), 'strength':(0,200,1)}
                        low, high, step = bounds[key]
                        entry = DraggableValue(frame, entries[key], low, high, step,
                            onchange=lambda a=address,c=channel: self._preview_dg_edit(a,c), width=width)
                    entry.pack(anchor='w')
                field(0, 'Pattern', 'pattern')
                field(1, 'Amplitude %', 'amplitude')
                field(2, 'Cycle (s)', 'period')
                if device.kind == COYOTE3:
                    field(3, 'Carrier 10–240', 'frequency')
                    field(4, '100% strength 0–200', 'strength', 7)
                curve = ttk.Frame(lane)
                curve.pack(fill='x', pady=(4, 1))
                ttk.Label(curve, text='Between points:').pack(side='left', padx=(0, 5))
                curve_combo = ttk.Combobox(curve, values=INTERPOLATIONS,
                    textvariable=entries['interpolation'], state='readonly', width=11)
                curve_combo.pack(side='left')
                curve_combo.bind('<<ComboboxSelected>>',
                    lambda e,a=address,c=channel: self._select_dg_interpolation(a,c))
                sub = ttk.Frame(lane)
                sub.pack(fill='x', pady=(5, 0))
                raw = ttk.Frame(lane)
                ttk.Label(raw, text='Raw steps 0–100 (advanced):').pack(side='left', padx=(0,5))
                custom = ttk.Entry(raw, textvariable=entries['custom'], width=29)
                custom.pack(side='left')
                custom.bind('<KeyRelease>', lambda e,a=address,c=channel: self._preview_dg_edit(a,c))
                ttk.Button(sub, text='Edit steps as text…', command=lambda f=raw: f.pack_forget() if f.winfo_manager() else f.pack(fill='x', pady=(4,0))).grid(row=0, column=0, sticky='w', padx=3, pady=2)
                ttk.Button(sub, text='Import MP3/WAV', command=lambda a=address,c=channel:
                    self._import_dg_audio(a,c)).grid(row=0, column=1, sticky='w', padx=3, pady=2)
                ttk.Button(sub, text='Import JSON', command=lambda a=address,c=channel:
                    self._import_dg_profile(a,c)).grid(row=1, column=0, sticky='w', padx=3, pady=2)
                ttk.Button(sub, text='Export JSON', command=lambda a=address,c=channel:
                    self._export_dg_profile(a,c)).grid(row=1, column=1, sticky='w', padx=3, pady=2)
                audio_label = tk.StringVar(value='')
                ttk.Label(lane, textvariable=audio_label, foreground='#526078', wraplength=340).pack(anchor='w')
                self.dg_cards[(address, channel)] = dict(graph=graph, enabled=enabled,
                       live=status, connection=conn, audio=audio_label)
                self._draw_dg_preview(address, channel)
            self.dg_channel_layouts.append((channels, lanes['A'], lanes['B']))
            ttk.Separator(card).pack(fill='x', pady=5)
            models = VIRTUAL_MODELS[device.kind]
            ttk.Label(card, text='Intiface:  ' + '   '.join(
                f'CH {1 if c == "A" else 2} = {models[c][1]} / {dg_virtual_address(address,c)}'
                for c in ('A','B')), foreground='#566276').pack(anchor='w')
        self._refresh_dg_card_statuses()
        self._layout_dg_columns()

    def _layout_dg_columns(self, _event=None):
        """Two channels beside each other on wide windows, stacked when narrow."""
        if not hasattr(self, 'dg_dashboard') or not self.dg_channel_layouts:
            return
        width = self.dg_dashboard.winfo_width()
        if width <= 1:
            return
        wide = width >= 780
        if self.dg_layout_is_wide is wide:
            return
        self.dg_layout_is_wide = wide
        for host, a, b in self.dg_channel_layouts:
            b.grid_forget()
            host.columnconfigure(0, weight=1)
            host.columnconfigure(1, weight=1 if wide else 0)
            if wide:
                b.grid(row=0, column=1, sticky='nsew', padx=3, pady=4)
            else:
                b.grid(row=1, column=0, sticky='nsew', padx=3, pady=4)

    def _select_dg_saved(self, _event=None):
        item = self._selected_ble_saved() if hasattr(self, 'ble_saved_items') else None
        address = item.address.upper().replace('-', ':') if item else ''
        opts = self.settings.dglab_enabled.get(address, {})
        for channel in ('A', 'B'):
            self.dg_mode_vars[channel].set(bool(opts.get(channel, False)))
        if item and item.kind in VIRTUAL_MODELS:
            labels = VIRTUAL_MODELS[item.kind]
            self.dg_virtual_map.set('  '.join(f'{channel}: {labels[channel][1]} [{dg_virtual_address(address, channel)}]'
                                             for channel in ('A', 'B')))
        elif item:
            self.dg_virtual_map.set('Coyote 2.0: BLE connection only; no virtual output devices')
        else:
            self.dg_virtual_map.set('Select a remembered DG-LAB controller')

    def _toggle_dg_mode(self, channel):
        item = self._selected_ble_saved()
        if not item or item.kind not in VIRTUAL_MODELS:
            self.dg_mode_vars[channel].set(False)
            self.ble_connection_status.set('Select a remembered Opossum or Coyote 3.0 first')
            return
        address = item.address.upper().replace('-', ':')
        self.settings.dglab_enabled.setdefault(address, {})[channel] = bool(self.dg_mode_vars[channel].get())
        self._append_log(f'{item.label} channel {channel}: exposure={self.dg_mode_vars[channel].get()}')
        self._save()

    def _pair_selected_ble(self):
        index = self.ble_choice.current()
        if index < 0 or index >= len(self.ble_candidates):
            self.ble_connection_status.set("First scan and select a recognized DG-LAB device")
            return
        device = self.ble_candidates[index]
        try:
            candidate = RememberedDevice(device.address, device.device_type, device.name[:80])
        except ValueError as exc:
            self.ble_connection_status.set(f"Cannot pair: {exc}")
            return
        self.ble_manager.pair(candidate)
        self.ble_connection_status.set(f"Connecting to {candidate.label}; saving once connected…")

    def _refresh_ble_saved(self):
        old_index = self.ble_saved_choice.current() if hasattr(self, 'ble_saved_choice') else -1
        self.ble_saved_items = list(self.ble_manager.devices.values())
        if hasattr(self, 'ble_saved_choice'):
            self.ble_saved_choice.configure(values=[
                f"{d.label} – {d.kind} [{self.ble_device_statuses.get(d.address, 'Not connected')}]"
                for d in self.ble_saved_items])
            if self.ble_saved_items:
                self.ble_saved_choice.current(min(max(old_index, 0), len(self.ble_saved_items) - 1))
            else:
                self.ble_saved_choice.set('')

    def _selected_ble_saved(self):
        index = self.ble_saved_choice.current()
        return self.ble_saved_items[index] if 0 <= index < len(self.ble_saved_items) else None

    def _reconnect_ble(self):
        device = self._selected_ble_saved()
        if device:
            self.ble_autoconnect.set(True)
            self._set_ble_autoconnect()
            self.ble_manager.reconnect(device.address)
        else:
            self.ble_connection_status.set("Select a remembered device first")

    def _reconnect_ble_all(self):
        self.ble_autoconnect.set(True)
        self._set_ble_autoconnect()
        self.ble_manager.reconnect()

    def _set_ble_autoconnect(self):
        self.settings.dglab_auto_connect = bool(self.ble_autoconnect.get())
        self.ble_manager.set_auto_connect(self.settings.dglab_auto_connect)
        self._save()

    def _forget_ble(self):
        device = self._selected_ble_saved()
        if device is None:
            self.ble_connection_status.set("Select a remembered device first")
            return
        self.ble_manager.forget(device.address)
        self.settings.dglab_enabled.pop(device.address.upper().replace('-', ':'), None)
        self.settings.dglab_patterns.pop(device.address.upper().replace('-', ':'), None)
        self.ble_device_statuses.pop(device.address, None)
        self.settings.dglab_remembered_devices = [
            d for d in self.settings.dglab_remembered_devices
            if d.get('address', '').upper().replace('-', ':') != device.address.upper().replace('-', ':')]
        self.settings.dglab_remembered = {}
        self._refresh_ble_saved()
        self._select_dg_saved()
        self._rebuild_dg_dashboard()
        self._update_ble_glance()
        self.ble_connection_status.set(f"Forgot {device.label} in the bridge; Windows pairing is unchanged")
        self._save()

    def _scan_dglab(self, mode: str = "normal"):
        if self.ble_scan_running:
            return
        if mode == "compare" and self.ble_baseline is None:
            self.ble_scan_status.set("First run 'Scan baseline (DG-LAB OFF)'.")
            return
        self.ble_scan_running = True
        scan_seconds = 7 if mode == "normal" else 15
        self.ble_scan_status.set(f"Scanning BLE advertisements for {scan_seconds} seconds...")
        def work():
            try:
                report = asyncio.run(diagnose_dglab(scan_seconds))
                if report.matched:
                    status = (f"Found {len(report.matched)} DG-LAB name match(es) among "
                              f"{report.total_visible} nearby BLE devices.")
                    details = "; ".join(
                        f"{d.device_type} ({d.name}, {d.address})" for d in report.matched)
                else:
                    status = (f"No named DG-LAB matches; {report.total_visible} BLE devices seen "
                              f"({report.unnamed_count} unnamed).")
                    details = "No DG-LAB name in BLE advertisements"
                # Common 0x180C is only a hint; never auto-label it as DG-LAB.
                candidates = [o for o in report.observations if o.candidate_reason]
                if candidates:
                    details += "; service/name candidates: " + " | ".join(
                        summarize_observation(o) for o in candidates[:8])
                nearby = ", ".join(report.other_names[:15]) or "none"
                details += f"; other advertised names: {nearby}"
                if mode == "baseline":
                    status += " Baseline recorded. Now turn DG-LAB ON and click Compare."
                elif mode == "compare":
                    new_devices = compare_scans(self.ble_baseline, report)
                    status += f" {len(new_devices)} new BLE address(es) since baseline."
                    if new_devices:
                        details += "; newly seen (strongest signal first): " + " | ".join(
                            summarize_observation(o) for o in new_devices[:12])
                    else:
                        details += "; no new addresses. Device may not be advertising, may be " \
                                   "connected elsewhere, or may already have been visible in baseline"
                self.ble_scan_events.put((status, details, mode, report))
            except ImportError:
                self.ble_scan_events.put(("Bluetooth support unavailable", "Install the 'bleak' dependency", "error", None))
            except Exception as exc:
                code = getattr(exc, "winerror", None) or getattr(exc, "errno", None)
                suffix = f" (code {code})" if code is not None else ""
                self.ble_scan_events.put((f"BLE scan failed: {type(exc).__name__}{suffix}",
                                          "Check Bluetooth adapter and device advertising mode", "error", None))
        threading.Thread(target=work, daemon=True, name="DG-LAB-BLE-Scanner").start()

    def _poll_events(self):
        while True:
            try:
                result = self.ble_scan_events.get_nowait()
            except queue.Empty:
                break
            self.ble_scan_running = False
            status, detail, mode, report = result
            if mode == "baseline":
                self.ble_baseline = report
            self.ble_scan_status.set(status)
            if report is not None and mode in ("normal", "compare"):
                self.ble_candidates = list(report.matched)
                self.ble_choice.configure(values=[f"{dev.device_type} ({dev.name})" for dev in self.ble_candidates])
                if self.ble_candidates:
                    self.ble_choice.current(0)
                else:
                    self.ble_choice.set("")
            self._append_log("DG-LAB BLE: " + status + " " + detail)
        while True:
            try:
                kind, data = self.ble_connection_events.get_nowait()
            except queue.Empty:
                break
            if kind == "remembered":
                updated = {r['address']: r for r in self.settings.dglab_remembered_devices}
                updated[data.serialize()['address']] = data.serialize()
                self.settings.dglab_remembered_devices = list(updated.values())
                self.settings.dglab_remembered = {}
                self.settings.dglab_auto_connect = True
                self.ble_autoconnect.set(True)
                self.ble_manager.set_auto_connect(True)
                self._refresh_ble_saved()
                self._select_dg_saved()
                self._rebuild_dg_dashboard()
                self._save()
            elif kind == "device-status":
                address, state = data
                self.ble_device_statuses[address.upper().replace('-', ':')] = state
                self._refresh_ble_saved()
                self._update_ble_glance()
                self._refresh_dg_card_statuses()
            elif kind == 'output-state':
                address, note = data
                self.dg_output_notes[address.upper().replace('-', ':')] = note
                self._refresh_dg_card_statuses()
            elif kind == 'output-frame':
                address, frame = data
                address = address.upper().replace('-', ':')
                self.dg_last_frames[address] = frame
                self.dg_output_notes.pop(address, None)
                self.dg_last_frame_times[address] = time.monotonic()
                for channel in ('A', 'B'):
                    self._draw_dg_preview(address, channel)
                self._refresh_dg_card_statuses()
                self._update_ble_glance()
            elif kind == "status":
                self.ble_connection_status.set(data)
                self._append_log("DG-LAB GATT: " + data)
        while True:
            try:
                probe_result = self.probe_events.get_nowait()
            except queue.Empty:
                break
            self.probe_running = False
            self.intiface_probe_status.set("Complete — see log")
            self._append_log("INTIFACE TEST: " + probe_result)
        if self.service:
            for _ in range(60):
                try:
                    kind, data = self.service.events.get_nowait()
                except queue.Empty:
                    break
                if kind == "broker":
                    self.broker_status.set(data)
                elif kind == "intiface":
                    self.intiface_status.set(data)
                elif kind == "userid":
                    self.vars["user_id"].set(data)
                    self.settings.user_id = int(data)
                    self._save()
                elif kind == "devices":
                    self._refresh_devices()
                    self._save()
                elif kind == "modes-changed":
                    self._refresh_devices()
                    self._append_log(data)
                elif kind == "error":
                    self.last_error.set(data)
                    self._append_log("ERROR: " + data)
                else:
                    self._append_log(data)
        if self.dg_last_frames:
            self._refresh_dg_card_statuses()
            self._update_ble_glance()
        self.root.after(150, self._poll_events)

    def _close(self):
        self.ble_manager.shutdown()
        self._disconnect()
        self.root.destroy()


def main():
    root = tk.Tk()
    MainWindow(root)
    root.mainloop()
