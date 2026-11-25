"""GUI smoke test. Runs headless against real Tk (skipped when no display is
available). No PiShock, Intiface or Bluetooth output is triggered: backend
events are injected into the same queues the real workers use."""
import queue
import time
from types import SimpleNamespace

import pytest

tk = pytest.importorskip('tkinter')

from pishock_bridge.models import Settings, Shocker, load_settings
from pishock_bridge.dglab_connection import RememberedDevice
from pishock_bridge.dglab_output import OPOSSUM, COYOTE3

OPO = RememberedDevice('AA:BB:CC:DD:EE:01', OPOSSUM, 'Opossum')
COY = RememberedDevice('AA:BB:CC:DD:EE:02', COYOTE3, 'Coyote 3.0')


def pump(root, ms=0):
    """Let Tk run timers for ``ms`` milliseconds."""
    if hasattr(root, 'advance'):  # headless stand-in used in CI sandboxes
        root.advance(max(ms, 50))
        return
    end = time.monotonic() + ms / 1000
    root.update()
    while time.monotonic() < end:
        time.sleep(0.02)
        root.update()


class FakeBluetooth:
    """Stands in for DGConnectionManager: the GUI tests never touch real Bluetooth."""
    def __init__(self, events, remembered=None, auto_connect=True):
        self.remembered, self.auto_connect, self.thread = remembered, auto_connect, None
        self.calls = []

    def start(self): self.calls.append('start')
    def pair(self, device): self.calls.append('pair')
    def reconnect(self): self.calls.append('reconnect')
    def set_auto_connect(self, value): self.auto_connect = value
    def configure_outputs(self, enabled, url, options): self.calls.append('configure')
    def shutdown(self): self.calls.append('shutdown')


class FakeService:
    def __init__(self):
        self.events = queue.Queue()
        self.running = True
        self.broker = SimpleNamespace(connected=True)
        self.tests = []
        self.updates = 0

    def update_settings(self):
        self.updates += 1

    def test_selected_beep(self, uid):
        self.tests.append(('beep', uid))

    def test_selected_vibration(self, uid):
        self.tests.append(('vibration', uid))

    def stop(self):
        self.running = False


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    import functools
    import pishock_bridge.ui.app as app_module
    from pishock_bridge.dglab_connection import DGMultiConnectionManager
    monkeypatch.setattr(app_module, 'DGMultiConnectionManager',
                        functools.partial(DGMultiConnectionManager, manager_factory=FakeBluetooth))
    from pishock_bridge.models import save_settings
    s = Settings(dglab_auto_connect=False,
                 dglab_remembered_devices=[OPO.serialize(), COY.serialize()])
    s.devices = [Shocker(11, 22, 'Collar')]
    s.set_enabled('11:22', 'shock', True)
    save_settings(s)
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip('no display available for Tk')
    root.withdraw() if hasattr(root, 'withdraw') else None
    from pishock_bridge.gui import MainWindow
    app = MainWindow(root)
    pump(root, 100)
    yield app
    try:
        app.close()
    except tk.TclError:
        pass


def test_pages_build_and_navigate(window):
    app = window
    assert set(app.pages) == {'dashboard', 'pishock', 'dglab', 'waveforms', 'intiface', 'log'}
    for name in app.pages:
        app.show_page(name)
        pump(app.root)
        assert app.page_name == name
    dash = app.pages['dashboard']
    assert len(dash.channel_tiles) == 4 and len(dash.mode_tiles) == 3
    assert dash.mode_tiles[('11:22', 'shock')]['var'].get() is True


def test_toggle_persists_even_with_invalid_form(window, tmp_path):
    """v0.2.4 bug: a half-typed timing value blocked unrelated toggles from being saved/applied."""
    app = window
    app.vars['shock_ms'].set('9..')  # invalid while typing
    tile = app.pages['dashboard'].channel_tiles[(COY.address, 'A')]
    tile['var'].set(True)
    app.set_dg_exposed(COY.address, 'A', True)
    saved = load_settings(tmp_path / 'PiShockIntifaceBridge' / 'settings.json')
    assert saved.dglab_enabled[COY.address]['A'] is True
    assert app.ble_manager.output_enabled[COY.address]['A'] is True
    assert app.form_dirty


def test_waveform_editing_converts_preset_and_autosaves(window, tmp_path):
    app = window
    app.dg_selected = COY.address
    app.show_page('waveforms')
    app.pages['waveforms'].rebuild()
    editor = app.pages['waveforms'].editors['A']
    editor.vars['pattern'].set('Sine')
    editor.select_pattern()
    assert editor.vars['interpolation'].get() == 'Sine'
    editor.graph_edit('down', 3, 80)
    editor.graph_edit('move', 3, 70)
    editor.graph_edit('up', 3, 70)
    assert editor.vars['pattern'].get() == 'Custom'
    assert editor.vars['interpolation'].get() == 'Sine'
    assert editor.vars['custom'].get().split(',')[3] == '70'
    editor.vars['interpolation'].set('Linear')
    editor.select_interpolation()
    pump(app.root, 400)
    saved = load_settings(tmp_path / 'PiShockIntifaceBridge' / 'settings.json')
    assert saved.dglab_patterns[COY.address]['A']['interpolation'] == 'Linear'
    assert 'B' not in saved.dglab_patterns.get(COY.address, {})
    # The dashboard preview follows the editor.
    assert app.pages['dashboard'].channel_tiles[(COY.address, 'A')]['pattern'].get() == 'Custom'
    # Dashboard quick switch updates the editor.
    app.pages['dashboard']._pattern(COY.address, 'A', 'Heartbeat')
    assert editor.vars['pattern'].get() == 'Heartbeat'


def test_live_dglab_and_pishock_events_reach_the_ui(window):
    app = window
    app.settings.dglab_enabled[OPO.address] = {'A': True, 'B': False}
    q = app.ble_connection_events
    q.put(('device-status', (OPO.address, 'Connected')))
    q.put(('intiface-state', (OPO.address, 'A', 'registered')))
    q.put(('output-frame', (OPO.address, {'packet_count': 6, 'A': {'level': 45, 'samples': (0, 20, 40, 45)},
                                            'B': {'level': 0, 'samples': (0, 0, 0, 0)}})))
    pump(app.root, 200)
    text, kind = app.channel_status(OPO.address, 'A')
    assert kind == 'ok' and 'input 45%' in text
    assert app.channel_status(OPO.address, 'B')[1] == 'off'
    tile = app.pages['dashboard'].channel_tiles[(OPO.address, 'A')]
    assert tile['level'].cget('text') == '45%'
    assert app.pill_dglab.value.cget('text') == '1/2 connected'

    service = FakeService()
    app.service = service
    service.events.put(('broker', 'Connected'))
    service.events.put(('intiface-session', {'uid': '11:22', 'mode': 'shock', 'state': 'registered'}))
    service.events.put(('command', {'uid': '11:22', 'mode': 'shock', 'text': '20% for 4s · ACK', 'ok': True}))
    pump(app.root, 200)
    assert app.pishock_kind == 'ok'
    mode = app.pages['dashboard'].mode_tiles[('11:22', 'shock')]
    assert mode['chip'].cget('text') == 'In Intiface'
    assert '20% for 4s' in mode['last'].cget('text')
    assert app.pill_intiface.value.cget('text') == '2 registered'
    app.test_shocker('11:22', 'beep')
    assert service.tests == [('beep', '11:22')]
    # Service ends by itself (e.g. wrong credentials) -> UI returns to disconnected.
    service.running = False
    pump(app.root, 200)
    assert app.service is None and app.pishock_kind == 'off'


def test_shocker_add_remove_and_pairing_flow(window):
    app = window
    page = app.pages['pishock']
    page.add_vars['client'].set('5')
    page.add_vars['shocker'].set('6')
    page.add_vars['name'].set('Leg')
    page._add()
    assert any(d.uid == '5:6' for d in app.settings.devices)
    assert '5:6' in page.tree.get_children()
    page.add_vars['client'].set('x')
    page._add()
    assert 'positive' in page.add_error.cget('text')
    app.remove_shocker('5:6')
    assert not any(d.uid == '5:6' for d in app.settings.devices)

    new = RememberedDevice('AA:BB:CC:DD:EE:03', OPOSSUM, '47L127')
    app.ble_connection_events.put(('remembered', new))
    pump(app.root, 200)
    assert new.address in app.ble_manager.devices
    assert len(app.pages['dashboard'].channel_tiles) == 6
    app.rename_device(new.address, 'Bedroom Opossum')
    assert app.ble_manager.devices[new.address].label == 'Bedroom Opossum'
    app.forget_device(new.address)
    assert new.address not in app.ble_manager.devices
    assert len(app.pages['dashboard'].channel_tiles) == 4


def test_theme_switch_rebuilds_and_close_saves(window, tmp_path):
    app = window
    app.show_page('waveforms')
    app.toggle_theme()
    assert app.settings.ui_dark is False and app.page_name == 'waveforms'
    assert len(app.pages['dashboard'].channel_tiles) == 4
    app.log('something failed badly', source='dglab', level='error')
    app.pages['log'].set_filter('problems')
    app.toggle_theme()
    assert app.settings.ui_dark is True
    app.close()
    saved = load_settings(tmp_path / 'PiShockIntifaceBridge' / 'settings.json')
    assert saved.ui_geometry
