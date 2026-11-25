"""Manual GUI smoke test under xvfb. No BLE or PiShock output is triggered."""
import os
import tempfile
import time
from types import SimpleNamespace
import tkinter as tk
from pathlib import Path
from pishock_bridge.models import Settings
from pishock_bridge.dglab_connection import RememberedDevice
from pishock_bridge.dglab_output import OPOSSUM, COYOTE3
import pishock_bridge.gui as gui

p1 = RememberedDevice('AA:BB:CC:DD:EE:01', OPOSSUM, 'Opossum')
p2 = RememberedDevice('AA:BB:CC:DD:EE:02', COYOTE3, 'Coyote 3.0')
s = Settings(dglab_auto_connect=False, dglab_remembered_devices=[p1.serialize(),p2.serialize()])
with tempfile.TemporaryDirectory() as home:
    os.environ['APPDATA'] = home
    gui.load_settings = lambda: s
    root = tk.Tk()
    window = gui.MainWindow(root)
    root.update()
    address = p2.address
    card = window.dg_cards[(address,'A')]
    entries = window.dg_profile_vars[(address,'A')]
    assert len(window.dg_cards) == 4
    assert len(window.dg_channel_layouts) == 2
    # Start with a preset and edit directly; confirm it converts to an editable smooth curve.
    entries['pattern'].set('Sine')
    entries['amplitude'].set('100')
    window._select_dg_pattern(address,'A')
    assert entries['interpolation'].get() == 'Sine'
    graph = card['graph']
    window._graph_edit(SimpleNamespace(x=165,y=12),address,'A','down')
    window._graph_edit(SimpleNamespace(x=165,y=20),address,'A','move')
    window._graph_edit(SimpleNamespace(x=165,y=20),address,'A','up')
    assert entries['pattern'].get() == 'Custom'
    assert entries['interpolation'].get() == 'Sine'
    # Switching interpolation is immediate, and saved on the existing debounce.
    entries['interpolation'].set('Linear')
    window._select_dg_interpolation(address,'A')
    root.after(370, lambda: None)
    root.update()
    time.sleep(.4)
    root.update()
    assert s.dglab_patterns[address]['A']['interpolation'] == 'Linear'
    assert 'B' not in s.dglab_patterns.get(address,{})
    # Wide must use side-by-side, narrow must stack.
    root.geometry('1150x800')
    root.update()
    assert window.dg_layout_is_wide is True, (window.dg_dashboard.winfo_width(),window.dg_layout_is_wide)
    host, lane_a, lane_b = window.dg_channel_layouts[1]
    assert lane_b.grid_info()['column'] == 1
    root.geometry('580x700')
    root.update()
    assert window.dg_layout_is_wide is False, (window.dg_dashboard.winfo_width(),window.dg_layout_is_wide)
    assert lane_b.grid_info()['row'] == 1
    root.geometry('1150x800')
    root.update()
    # scroll to a device overview for an optional screenshot
    window.canvas.yview_moveto(0.10)
    root.update()
    try:
        from PIL import ImageGrab
        ImageGrab.grab().save('/mnt/data/PiShock-Intiface-v0.2.4-dashboard-preview.png')
    except Exception as exc:
        print('Screenshot unavailable:',exc)
    window._close()
print('PASS GUI waveform conversion, instant interpolation, per-channel persistence, responsive channel grid')
