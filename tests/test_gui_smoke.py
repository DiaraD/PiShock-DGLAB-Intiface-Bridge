"""GUI smoke test. Runs headless against real Tk (skipped when no display is
available). No PiShock, Intiface or Bluetooth output is triggered: backend
events are injected into the same queues the real workers use."""
import queue
import json
import threading
import time
from types import SimpleNamespace

import pytest

tk = pytest.importorskip('tkinter')

from pishock_bridge.models import Settings, Shocker, load_settings
from pishock_bridge.dglab_connection import RememberedDevice
from pishock_bridge.dglab_output import OPOSSUM, COYOTE3

OPO = RememberedDevice('AA:BB:CC:DD:EE:01', OPOSSUM, 'Opossum')
COY = RememberedDevice('AA:BB:CC:DD:EE:02', COYOTE3, 'Coyote 3.0')
PAW = RememberedDevice('AA:BB:CC:DD:EE:03', 'DG-LAB Pawprint button sensor', 'Paw')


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
                 dglab_remembered_devices=[OPO.serialize(), COY.serialize(), PAW.serialize()])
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
    assert set(app.pages) == {'dashboard', 'pishock', 'dglab', 'waveforms', 'intiface', 'control', 'scenes',
                              'voice', 'session', 'stories', 'log', 'settings'}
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


def test_waveform_library_customize_and_step_painting(window, tmp_path):
    app = window
    app.dg_selected = COY.address
    app.show_page('waveforms')
    page = app.pages['waveforms']
    page.rebuild()
    assert len([k for k in page.tiles if k.startswith('dg:')]) == 24     # all DG-LAB classics
    page.choose('dg:TIDE')
    assert app.profile(COY.address, 'A').pattern == 'dg:TIDE' and page.tiles['dg:TIDE'].selected
    assert app.pages['dashboard'].channel_tiles[(COY.address, 'A')]['pattern'].get() == 'Tide'
    page.customize()                                                     # official -> editable steps
    profile = app.profile(COY.address, 'A')
    assert profile.pattern == 'Custom' and len(profile.custom_values()) == 23 and profile.has_own_frequencies()
    editor = page.steps
    editor.set_steps((0,) * 23, profile.custom_freq_values(), True, profile.frequency, 'Step')
    x0, pw, (iy, ih), _freq = editor._lanes()
    editor._paint(SimpleNamespace(x=x0 + 1, y=iy), False, start=True)       # top of first bar = 100 %
    editor._paint(SimpleNamespace(x=x0 + pw * 0.5, y=iy), False)           # drag: fills the skipped bars
    editor._done()
    values = app.profile(COY.address, 'A').custom_values()
    assert values[0] == 100 and values[5] == 100 and values[-1] == 0
    page.interp_changed('Linear')
    page.vars['steps'].set('8')
    page.steps_changed()
    pump(app.root, 400)
    saved = load_settings(tmp_path / 'PiShockIntifaceBridge' / 'settings.json')
    a = saved.dglab_patterns[COY.address]['A']
    assert a['pattern'] == 'Custom' and a['interpolation'] == 'Linear' and len(a['custom'].split(',')) == 8
    # Channel B is independent.
    page.select_channel('B')
    page.choose('Sine')
    assert app.profile(COY.address, 'B').pattern == 'Sine' and app.profile(COY.address, 'A').pattern == 'Custom'
    # The dial's +/- changes the Coyote maximum strength.
    before = app.profile(COY.address, 'B').strength
    page.dials['B'].adjust(1)
    assert app.profile(COY.address, 'B').strength == before + 1
    # Dashboard quick switch reaches the open editor.
    app.pages['dashboard']._pattern(COY.address, 'B', 'dg:HEARTBEAT')
    assert 'Heartbeat' in page.editor_card.title_label.cget('text')
    # An Opossum shows its own official set.
    page.select_device(OPO.address)
    assert len([k for k in page.tiles if k.startswith('ovc:')]) == 20


def test_shows_as_model_and_settings_page(window, tmp_path):
    app = window
    app.show_page('intiface')
    app.set_model('11:22:shock', 'X', 'W')
    app.set_model(f'dg:{COY.address}:A', 'R', 'W')
    saved = load_settings(tmp_path / 'PiShockIntifaceBridge' / 'settings.json')
    assert saved.intiface_models == {'11:22:shock': 'X', f'dg:{COY.address}:A': 'R'}
    assert app.dglab_options()[COY.address].models == {'A': 'R', 'B': 'W'}
    tile = app.pages['dashboard'].mode_tiles[('11:22', 'shock')]
    assert tile  # rebuilt after the model change
    assert 'Ferri' in app.pages['pishock'].mode_addr['shock'].cget('text')
    app.show_page('settings')
    app.vars['vibration_ms'].set('7')
    app.reset_timing_defaults()
    assert app.vars['vibration_ms'].get() == '2' and app.vars['beep_cooldown_ms'].get() == '2'
    app.vars['shock_cooldown_ms'].set('0')
    app.vars['max_pulse_ms'].set('0')
    assert app.save_form()
    assert app.settings.shock_cooldown_ms == 0 and app.settings.max_pulse_ms == 0
    app.set_theme(False)
    assert app.settings.ui_dark is False and app.page_name == 'settings'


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
    assert app.pill_dglab.value.cget('text') == '1/3 connected'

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


def test_control_and_scenes_pages_and_pawprint_tile(window, tmp_path):
    import socket
    from pishock_bridge.models import load_settings
    app = window
    # Allow external control for one output: saved, and shown on the Control page
    app.show_page('control')
    app.set_external('dglab:AA:BB:CC:DD:EE:01:A', True)
    pump(app.root)
    assert load_settings().external_allowed('dg:AA:BB:CC:DD:EE:01:A')
    assert not load_settings().external_allowed('dg:AA:BB:CC:DD:EE:01:B')
    # Bad values are refused without touching the saved settings
    assert app.apply_control_settings(api_port=80) is False
    assert 'api_port' in app.last_error and load_settings().api_port == 54830
    # Turning the API on creates a token and starts listening
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    assert app.apply_control_settings(api_enabled=True, api_port=port)
    assert len(app.settings.api_token) >= 20 and load_settings().api_token == app.settings.api_token
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and app.pages['control'].api_chip.cget('text') != 'Listening':
        pump(app.root, 50)
        app._drain()
        app.pages['control'].refresh_server()
    assert app.pages['control'].api_chip.cget('text') == 'Listening'
    assert app.settings.api_token not in app.pages['control'].token_label.cget('text')   # masked

    # Scenes: examples, and a refused play (example IDs are placeholders)
    app.show_page('scenes')
    scenes = app.pages['scenes']
    scenes.add_examples()
    assert (tmp_path / 'PiShockIntifaceBridge' / 'scenes' / 'example-warm-up.json').exists()
    app.play_scene_file('example-warm-up')
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and 'Scene not started' not in app.last_error:
        pump(app.root, 50)
        app._drain()
    assert 'unknown output' in app.last_error

    # Pawprint: live tile on the dashboard
    app.show_page('dashboard')
    dash = app.pages['dashboard']
    assert PAW.address in dash.sensor_tiles and PAW.address not in {a for a, _c in dash.channel_tiles}
    app.ble_connection_events.put(('device-status', (PAW.address, 'Connected')))
    app.ble_connection_events.put(('pawprint', (PAW.address, 'button', {'pressed': True})))
    app.ble_connection_events.put(('pawprint', (PAW.address, 'status', {'battery': 64})))
    pump(app.root, 200)
    app._drain()
    tile = dash.sensor_tiles[PAW.address]
    assert tile['button'].cget('text') == '● Pressed' and tile['battery'].cget('text') == 'Battery 64%'


def test_scene_editor_http_card_civet_and_coyote2_tiles(tmp_path, monkeypatch):
    """Separate window with a Civet and a Coyote 2.0 remembered."""
    import functools
    import socket
    import pishock_bridge.ui.app as app_module
    from pishock_bridge.dglab_connection import DGMultiConnectionManager
    from pishock_bridge.models import save_settings
    monkeypatch.setenv('APPDATA', str(tmp_path))
    monkeypatch.setattr(app_module, 'DGMultiConnectionManager',
                        functools.partial(DGMultiConnectionManager, manager_factory=FakeBluetooth))
    civet = RememberedDevice('AA:BB:CC:DD:EE:06', 'DG-LAB Civet edging sensor', 'Civet')
    coy2 = RememberedDevice('AA:BB:CC:DD:EE:07', 'DG-LAB Coyote e-stim 2.0', 'Old Coyote')
    s = Settings(dglab_auto_connect=False, dglab_remembered_devices=[OPO.serialize(), civet.serialize(),
                                                                       coy2.serialize()])
    save_settings(s)
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip('no display available for Tk')
    from pishock_bridge.gui import MainWindow
    app = MainWindow(root)
    pump(root, 100)
    try:
        dash = app.pages['dashboard']
        # Coyote 2.0 is a real output now: two channel tiles, and a swap switch that is saved
        assert (coy2.address, 'A') in dash.channel_tiles and (coy2.address, 'B') in dash.channel_tiles
        app.set_dg_swap(coy2.address, True)
        assert load_settings().dglab_swap == {coy2.address: True}
        assert app.hub.dglab_options()[coy2.address].swap_channels is True
        assert any(o['id'] == f'dglab:{coy2.address}:A' for o in app.hub.describe_outputs())
        # Civet tile follows live pressure
        assert dash.sensor_tiles[civet.address]['kind'] == 'civet'
        app.ble_connection_events.put(('device-status', (civet.address, 'Connected')))
        pump(root, 200)
        app._drain()                      # the next batch has only pressure readings
        # Not calibrated yet: the fixed 'Squeeze at' threshold (10 kPa) applies, held for at least 0.2 s.
        for i, kpa in enumerate((2.0, 6.5, 12.25, 12.25, 12.25)):
            app.ble_connection_events.put(('civet', (civet.address, 'pressure', {'kpa': kpa, 't': 1000 + i / 10})))
        pump(root, 200)
        app._drain()
        tile = dash.sensor_tiles[civet.address]['tile']
        assert tile.value.cget('text') in ('12.2 kPa', '12.3 kPa')
        assert tile.state.cget('text') == 'Squeeze' and 'Not calibrated' in tile.status.cget('text')
        app.set_sensor_option('civet', civet.address, 'squeeze_kpa', 15.0)
        assert load_settings().civet == {civet.address: {'squeeze_kpa': 15.0}}

        # Guided calibration through the dialog
        from pishock_bridge.ui.civet import CivetRunDialog
        dialog = CivetRunDialog.open(app, civet.address, 'calibrate')
        dialog.start()
        run = app.hub.civet_runs[civet.address][1]
        t = run.start
        while t <= run.start + run.total_s + 0.5:
            clench = run.prompt(t)['phase'].startswith('clench')
            app.ble_connection_events.put(('civet', (civet.address, 'pressure',
                                                     {'kpa': 6.0 + (5.0 if clench else 0) + (0.05 if int(t * 10) % 2 else 0),
                                                      't': t})))
            t += 0.1
        for _ in range(3):
            pump(root, 50)
            app._drain()
        assert dialog.prompt.cget('text') == 'Calibrated' and not dialog.running
        assert abs(load_settings().civet[civet.address]['calibration']['amplitude'] - 5.0) < 0.3
        dialog.close()
        assert not dialog.alive
        app._drain()
        assert tile.status.cget('text').startswith('Calibrated')

        # Idle leak test: start, record 3 minutes, stop early and keep the result
        leak = CivetRunDialog.open(app, civet.address, 'leak')
        leak.minutes.set('60')
        leak.start()
        run = app.hub.civet_runs[civet.address][1]
        for i in range(1850):
            app.ble_connection_events.put(('civet', (civet.address, 'pressure',
                                                     {'kpa': 10.0 - i * 0.0002, 't': run.start + i / 10})))
            if i % 300 == 0:
                app._drain()
        app._drain()
        monkeypatch.setattr('pishock_bridge.ui.civet.messagebox.askyesnocancel', lambda *a, **k: True)
        leak.close()                      # 'Stop early' → keep the results
        app._drain()
        assert leak.prompt.cget('text') == 'Leak measured' and leak.alive
        assert load_settings().civet[civet.address]['leak']['rate_per_min'] < 0
        leak.close()

        # Prolonged test result: comparison table and 'Use recommended'
        from pishock_bridge.civet_detect import VARIANTS
        rows = [{'sensitivity': n, 'adaptive': a, 'prompts': 20, 'detected': 20 if a else 12, 'recall': 1.0 if a else 0.6,
                 'extra': 0, 'extra_per_hour': 0.0, 'latency_s': 1.1, 'shifts': 0, 'end_strength': 70,
                 'baseline_change': -1.0} for n, a in VARIANTS]
        test = CivetRunDialog.open(app, civet.address, 'test')
        test.running = True
        bells = []
        monkeypatch.setattr(app.root, 'bell', lambda: bells.append(1))
        test.on_event('civet.test', {'sensor': f'civet:{civet.address}', 'phase': 'clench', 'prompt': 'Clench now and hold',
                                     'prompt_number': 3, 'prompts': 20, 'seconds_left': 2.5, 'progress': 0.2})
        assert test.prompt.cget('text') == 'Clench now and hold' and bells
        test.on_event('civet.test', {'sensor': f'civet:{civet.address}', 'phase': 'done', 'rows': rows,
                                     'recommended': rows[0], 'minutes': 30})

        def widgets(w):
            yield w
            for child in w.winfo_children():
                yield from widgets(child)

        def text_of(w):
            try:
                return str(w.cget('text'))
            except tk.TclError:   # frames have no text
                return ''
        texts = [text_of(w) for w in widgets(test.result)]
        assert 'Use recommended: low, adapt on' in texts and test.prompt.cget('text') == 'Test finished'
        next(w for w in widgets(test.result) if text_of(w).startswith('Use recommended')).invoke()
        assert load_settings().civet[civet.address]['sensitivity'] == 'low'
        test.close()

        # HTTP card: turning it on creates a token and listens
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        assert app.apply_control_settings(http_enabled=True, http_port=port)
        assert app.settings.api_token
        control = app.pages['control']
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and control.http_chip.cget('text') != 'Listening':
            pump(root, 50)
            app._drain()
            control.refresh_server()
        assert control.http_chip.cget('text') == 'Listening'

        # Scene editor: new → invalid → valid → save → listed → duplicate → delete
        app.show_page('scenes')
        scenes = app.pages['scenes']
        scenes.new()
        assert scenes.file_name.get() == 'new-scene-1'
        scenes.text.delete('1.0', 'end')
        scenes.text.insert('1.0', '{"steps": [{"do": "nope"}]}')
        assert scenes.validate() is None and 'unknown' in scenes.check.cget('text')
        scenes.text.delete('1.0', 'end')
        scenes.text.insert('1.0', '{"name": "Mine", "steps": [{"do": "set", "output": '
                                  f'"dglab:{OPO.address}:A", "level": 20}}]}}')
        assert scenes.validate() is not None and 'Allow external control' in scenes.check.cget('text')
        app.set_external(f'dglab:{OPO.address}:A', True)
        scenes.validate()
        assert 'ready to play' in scenes.check.cget('text')
        scenes.file_name.set('my scene')
        assert scenes.save()
        folder = tmp_path / 'PiShockIntifaceBridge' / 'scenes'
        assert (folder / 'my scene.json').exists()
        scenes.file_name.set('../evil')
        assert not scenes.save() and 'not saved' in app.last_error
        scenes.duplicate('my scene')
        assert scenes.file_name.get() == 'my scene copy'
        monkeypatch.setattr('pishock_bridge.ui.pages.scenes.messagebox.askyesno', lambda *a, **k: True)
        scenes.delete('my scene')
        assert not (folder / 'my scene.json').exists()
    finally:
        try:
            app.close()
        except tk.TclError:
            pass


def test_voice_page_install_settings_voices_and_audio_events(window, tmp_path):
    import sys
    from test_play_install import Fakes
    from pishock_bridge.play.install import Installer
    app = window
    fakes = Fakes()
    app._voice_installer = Installer(tmp_path / 'voice', run=fakes.run, download=fakes.download, gpu=fakes.gpu,
                                     reference=fakes.reference)
    app.show_page('voice')
    page = app.pages['voice']
    page.installer = app._voice_installer
    page.refresh()
    pump(app.root)
    assert 'Not installed' in page.install_text.get()
    assert str(page.install_button['state']) == 'normal' and str(page.repair_button['state']) == 'disabled'
    page.start_install(False)
    deadline = time.monotonic() + 5
    while not page.job.done.is_set() and time.monotonic() < deadline:
        pump(app.root, 50)
    pump(app.root, 500)
    assert page.job.error is None, page.job.lines[-5:]
    assert 'Installed' in page.install_text.get() and 'RTX 4090' in page.install_text.get()
    play = load_settings().play
    assert play['enabled'] and play['engine'] == 'chatterbox' and play['offline'] and 'blend' in play['voices']
    assert app.hub.audio is not None                       # speech started (its worker can't run here: degrades)
    assert str(page.install_button['state']) == 'disabled' and str(page.repair_button['state']) == 'normal'
    # settings: invalid values are refused, valid ones saved and applied
    assert not app.apply_play_settings(output='earbuds')
    assert page.apply(output='headphones') and load_settings().play['output'] == 'headphones'
    page._new_voice('warm', {'reference_wav': str(tmp_path / 'warm.wav')})
    assert set(load_settings().play['voices']) == {'blend', 'warm'}
    pump(app.root)
    names = [w.cget('text') for row in page.voice_rows.winfo_children() for w in row.winfo_children()
             if isinstance(w, tk.Widget) and w.winfo_class() == 'TLabel']
    assert any('blend' in n for n in names) and any('warm' in n for n in names)
    page.apply(default_voice='warm')
    page.remove_voice('warm')
    assert set(load_settings().play['voices']) == {'blend'} and load_settings().play['default_voice'] == 'blend'
    # microphone events reach the page
    app.hub.bus.publish('hear.level', {'db': -35.0, 'muted': False})
    app.hub.bus.publish('hear.text', {'text': 'I am still here.'})
    pump(app.root, 300)
    assert page.level_text.cget('text') == '-35 dB' and 'still here' in page.heard.get()
    page.speak()                                           # never raises, even without a working voice
    assert page.speak_status.get()                         # says what is happening to the line
    # The fake install's speech program can't run, so the real line soon reports its own error. Check the
    # page with a line id of the test's own, so that report (another id) can't overwrite the result.
    page._speak_id = speech = 'test-line'
    app.hub.bus.publish('play.spoken', {'id': speech, 'interrupted': False, 'error': 'speech unavailable: x'})
    pump(app.root, 300)
    assert page.speak_status.get() == 'Not spoken: speech unavailable: x'
    # Listen with: the Windows default microphone first; a saved one that isn't plugged in stays visible
    assert page.mic_box.cget('values')[0] == 'Windows default microphone'
    page.apply(mic_device='Headset Microphone, MME')
    page.on_show()
    assert page.mic_choice.get() == 'Headset Microphone, MME (not found now)'
    page.mic_choice.set('Windows default microphone')
    page.choose_mic()
    assert load_settings().play['mic_device'] == ''
    # Sound to: the Windows default first; a saved device that isn't plugged in stays visible
    assert page.device_box.cget('values')[0] == 'Windows default device'
    page.apply(speaker='Headset, MME')
    page.on_show()
    assert page.device_choice.get() == 'Headset, MME (not found now)'
    page.device_choice.set('Windows default device')
    page.choose_device()
    assert load_settings().play['speaker'] == ''
    page.apply(enabled=False)
    assert app.hub.audio is None


def give_devices(app, monkeypatch):
    from pishock_bridge.dglab_connection import RememberedDevice
    from pishock_bridge.dglab_output import COYOTE3, OPOSSUM
    from pishock_bridge.dglab_pawprint import PAWPRINT
    paws = {n: f"C0:00:00:00:01:0{n}" for n in (1, 2, 3, 4)}
    devices = [RememberedDevice("C0:00:00:00:00:01", COYOTE3, "Powerbox"),
               RememberedDevice("C0:00:00:00:00:02", OPOSSUM, "Opossum")]
    devices += [RememberedDevice(a, PAWPRINT, f"Paw {n}") for n, a in paws.items()]
    for device in devices:
        app.hub.ble_manager.devices[device.address] = device
        app.hub.dg_status[device.address] = "Connected"
    app.settings.pawprint = {a: {"color": n} for n, a in paws.items()}
    app.show_page('session')
    app.pages['session'].rescan()


def test_stories_page_checks_adds_and_shows_a_story(window, tmp_path, monkeypatch):
    from pishock_bridge.session import storyplay, toys
    app = window
    monkeypatch.setattr("pishock_bridge.models.config_directory", lambda: tmp_path)
    give_devices(app, monkeypatch)
    app.show_page('stories')
    page = app.pages['stories']
    pump(app.root, 50)
    assert page.title.get() == "Test round" and set(page.place_vars) >= {"vibe-a", "vibe-b", "estim-a"}
    page.place_vars["vibe-a"].set("base")
    page.today_vars["cage"].set(True)
    page.save_toys()
    assert toys.load() == {"places": {k: v.get() for k, v in page.place_vars.items()}, "today": ["cage"], "strength": 100}
    assert "cage" in page.toy_note.get()
    from pishock_bridge.session import strengths
    page.fill_strengths()
    output = next(o for o in page._strength_config().outputs if o.name == "vibe-a")
    page.strength_vars[("vibe-a", "top")].set("35")
    assert page.save_strength(output, "top")["top"] == 35
    assert strengths.load()["vibes"]["numbers"]["feel"]["vibe-a"]["top"] == 35
    page.strength_vars[("vibe-a", "top")].set("lots")
    assert page.save_strength(output, "top") is None and page.strength_vars[("vibe-a", "top")].get() == "35"
    page.strength.set("60 %")
    page.save_toys()
    assert toys.load()["strength"] == 60
    app.root.clipboard_clear()
    app.root.clipboard_append("title: Mine\n[start]\nsay: Hello.\n-> gone")
    page.paste()
    assert page.title.get() == "Mine" and "no scene [gone]" in page.check_text.get()
    page._go()                                              # says why instead of doing nothing
    assert "gone" in app.last_error
    page.judge("remove")
    assert "Mine" not in page.titles.cget("values") and storyplay.notes()["Mine"]["verdict"] == "remove"
    page.copy_report()
    assert "verdicts" in app.root.clipboard_get()
    snap = {"running": True, "state": "playing", "title": "Test round", "scene": "hold", "task": "Keep both hands up.",
            "line": {"tone": "tease", "text": "Almost there."}, "say": "", "error": "", "left_s": 12, "counting": "wait",
            "levels": {"vibe-a": 40}, "debt": 3, "position": "hands-up", "zaps": {"sent": 1, "failed": 0}, "verdict": ""}
    page.show_story(snap)
    pump(app.root, 50)
    assert "hold" in page.state_text.get() and page.display.task.cget("text") == "Keep both hands up."
    page.show_story({**snap, "running": False, "state": "over", "error": "stopped with B1"})
    page.title.set("Test round")
    page.show_story({**snap, "running": False, "state": "over", "error": "stopped with B1"})
    assert str(page.again_button.cget("state")) == "normal"
    page.display.close()


def test_session_page_fills_itself_from_the_bridge_and_runs_a_session(window, tmp_path, monkeypatch):
    from pishock_bridge.dglab_connection import RememberedDevice
    from pishock_bridge.dglab_output import COYOTE3
    from pishock_bridge.dglab_pawprint import PAWPRINT
    from pishock_bridge.session.conductor import FakeConductor
    app = window
    hub = app.hub
    paws = {n: f"C0:00:00:00:01:0{n}" for n in (1, 2, 6)}
    devices = [RememberedDevice("C0:00:00:00:00:01", COYOTE3, "Powerbox")]
    devices += [RememberedDevice(a, PAWPRINT, f"Paw {n}") for n, a in paws.items()]
    for device in devices:
        hub.ble_manager.devices[device.address] = device
        hub.dg_status[device.address] = "Connected"
    app.settings.pawprint = {a: {"color": n} for n, a in paws.items()}
    monkeypatch.setattr(app, "session_key", lambda: "sk-test")
    app.show_page('session')
    page = app.pages['session']
    page.rescan()
    pump(app.root)
    session = load_settings().session
    assert session["buttons"] == {"B1": f"pawprint:{paws[1]}", "B2": f"pawprint:{paws[2]}"}
    assert session["beacon"] == ""                         # four buttons, no light: paw 6 gets no role
    assert set(page.button_vars) == {"B1", "B2", "B3", "B4", "civet"}
    page.bt_limit.set("2")
    page._save_bluetooth_limit()
    assert load_settings().session["bluetooth_limit"] == 2
    page.bt_limit.set("7")
    page._save_bluetooth_limit()
    assert {o["name"] for o in session["outputs"]} >= {"estim-a", "estim-b"}
    assert page.button_vars["B1"].get().startswith("Paw 1")
    # the Master isn't set yet: not ready
    assert not page.ready
    assert app.apply_session_settings(openwebui_url="http://127.0.0.1:1", master_model_id="master")
    page.rescan()
    assert page.ready
    # invalid edits are refused
    assert not app.apply_session_settings(outputs=[{"id": "dglab:x:A", "name": "Bad Name", "role": "level",
                                                    "ceiling": 10}])
    page._set_output(0, ceiling="45")
    assert load_settings().session["outputs"][0]["ceiling"] == 45
    # a pulse output gets Diara's zap limits (length and gap), and the length of the session is his
    page._set_output(1, role="pulse", rebuild=True)
    page._set_output(1, max_seconds="5", gap_s="0")
    saved_out = load_settings().session["outputs"][1]
    assert saved_out["role"] == "pulse" and saved_out["max_seconds"] == 5 and saved_out["gap_s"] == 0
    page._set_output(1, role="level", rebuild=True)
    page.minutes.set("0")
    page._save_minutes()
    assert load_settings().session["session_minutes"] == 0
    page.minutes.set("30")
    page._save_minutes()
    page.reset_ledger()
    assert "debt 0 of 5" in page.ledger_text.get()
    # start (with a scripted Master), watch, stop
    real_start = hub.start_session
    monkeypatch.setattr(hub, "start_session", lambda **kw: real_start(conductor=FakeConductor({"*": None})))
    page.start()
    pump(app.root, 600)
    assert hub.session is not None and "Waiting to open" in page.state_text.get()
    assert str(page.stop_button["state"]) == "normal" and str(page.start_button["state"]) == "disabled"
    page.hotkey("stop")
    page.hotkey("end")
    deadline = time.monotonic() + 5
    while hub.session.thread.is_alive() and time.monotonic() < deadline:
        pump(app.root, 50)
    deadline = time.monotonic() + 4                 # the page hears the end on the next published state
    while "Ended" not in page.state_text.get() and time.monotonic() < deadline:
        pump(app.root, 100)
    assert "Ended" in page.state_text.get()


def test_settings_page_session_card(window, monkeypatch):
    app = window
    stored = {}
    monkeypatch.setattr(app, "store_session_key", lambda v: stored.update(key=v))
    monkeypatch.setattr(app, "session_key", lambda: stored.get("key", ""))
    page = app.pages['settings']
    page.owui_url.set("http://127.0.0.1:3000/")
    page.owui_key.set("sk-abc")
    page.owui_model.set("masterqwen38-27b")
    page._session_save()
    assert stored == {"key": "sk-abc"} and page.owui_key.get() == ""
    session = load_settings().session
    assert session["openwebui_url"] == "http://127.0.0.1:3000" and session["master_model_id"] == "masterqwen38-27b"
    assert "sk-abc" not in json.dumps(load_settings().session)                  # the key is never in settings.json
    page.owui_url.set("localhost:3000")
    page._session_save()
    assert load_settings().session["openwebui_url"] == "http://127.0.0.1:3000"


def test_scenes_page_paste_ai_answer_copy_the_problem_and_split(window):
    """What an AI wrote, pasted as it comes: the editor cleans it up, says exactly what is wrong (with the
    line), and copies that for the AI (report of 2026-12-18)."""
    import json as _json
    app = window
    app.set_external(f'dglab:{OPO.address}:A', True)
    app.show_page('scenes')
    page = app.pages['scenes']
    out = f'dglab:{OPO.address}:A'

    def clipboard(text):
        app.root.clipboard_clear()
        app.root.clipboard_append(text)

    # one scene, fenced, with words around it and steps keyed by action: opens as clean JSON, ready
    keyed = {"name": "Keyed warm-up", "steps": [{"set": {"output": out, "level": 20}}, {"wait": 5}, {"stop": True}]}
    clipboard('Here you go:\n```json\n' + _json.dumps(keyed) + '\n```\nHave fun!')
    page.paste_answer()
    text = page.text.get('1.0', 'end')
    assert '"do": "set"' in text and '```' not in text and 'ready to play' in page.check.cget('text')
    assert str(page.copy_error_button['state']) == 'disabled'
    # broken JSON: the error names the line and shows it; Copy for the AI copies a fix request
    clipboard('{\n  "name": "x",\n  "steps": [\n    {"do": "wait" "seconds": 5}\n  ]\n}')
    page.paste_answer()
    shown = page.check.cget('text')
    assert 'line 4, column 19' in shown and '{"do": "wait" "seconds": 5}' in shown
    assert str(page.copy_error_button['state']) == 'normal'
    page.copy_error()
    copied = app.root.clipboard_get()
    assert copied.startswith("The bridge's scene editor did not accept the scene:")
    assert '{"do": "wait" "seconds": 5}' in copied and 'answer with the corrected scene JSON only' in copied
    # several problems at once
    page.text.delete('1.0', 'end')
    page.text.insert('1.0', _json.dumps({"steps": [{"do": "set", "output": out, "level": 300},
                                                    {"do": "light", "color": "pink"}]}))
    page.validate()
    assert '2 problems' in page.check.cget('text') and '"color" must be one of' in page.check.cget('text')
    # several scenes pasted into the editor: Split lists them, each with its check; Save all saves the good ones
    good = {"name": "Good one", "steps": [{"do": "set", "output": out, "level": 10}]}
    bad = {"name": "Bad one", "steps": [{"do": "light", "color": "pink"}]}
    page.text.delete('1.0', 'end')
    page.text.insert('1.0', _json.dumps({"scenes": [good, bad]}))
    page.validate()
    assert 'holds 2 scenes' in page.check.cget('text') and str(page.split_button['state']) == 'normal'
    page.split()
    assert len(page.ai_scenes) == 2 and '1 of them have problems' in page.ai_status.cget('text')
    page.save_ai_scenes()
    folder = load_settings.__globals__['config_directory']() / 'scenes'
    assert (folder / 'Good one.json').exists() and not (folder / 'Bad one.json').exists()
    # an empty clipboard says so
    app.root.clipboard_clear()
    page.paste_answer()
    assert 'clipboard holds no text' in page.check.cget('text')


def test_scenes_page_writes_scenes_with_ai(window, monkeypatch):
    import json as _json
    import queue as _queue
    app = window
    app.set_external(f'dglab:{OPO.address}:A', True)
    app.show_page('scenes')
    page = app.pages['scenes']
    # Not set up yet: a clear message, no request
    page.ai_text.insert('1.0', 'two short warm-ups')
    page.ai_write()
    assert 'Set up Open WebUI first' in page.ai_status.cget('text')
    # Copy instructions for any AI: the brief with this bridge's IDs and the wish
    copied = []
    monkeypatch.setattr(app, 'copy_text', lambda text, what: copied.append(text))
    page.ai_copy()
    assert f'dglab:{OPO.address}:A' in copied[0] and copied[0].endswith('two short warm-ups')
    # Write it: a scripted model returns two scenes
    app.settings.session = {**(app.settings.session or {}), 'openwebui_url': 'http://127.0.0.1:1'}
    monkeypatch.setattr(app, 'session_key', lambda: 'sk-test')
    page.ai_model.set('writer')
    scenes = [{'name': f'Warm-up {i}', 'steps': [{'do': 'ramp', 'output': f'dglab:{OPO.address}:A', 'to': 20 + i,
                                                   'seconds': 30}]} for i in (1, 2)]
    calls = []
    limits = []
    page.ai_max_tokens.set('2048')
    page.ai_timeout.set('60')

    def fake_complete(url, key, model, messages, timeout=0, max_tokens=0, cancel=None, on_progress=None):
        calls.append((url, key, model))
        limits.append((max_tokens, timeout, cancel is not None))
        return _json.dumps({'scenes': scenes})
    monkeypatch.setattr('pishock_bridge.hub.scene_ai.openwebui_complete', fake_complete)
    page.ai_write()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and not page.ai_scenes:
        pump(app.root, 50)
        app._drain()
    assert calls == [('http://127.0.0.1:1', 'sk-test', 'writer')] and len(page.ai_scenes) == 2
    assert '2 scenes written' in page.ai_status.cget('text')
    assert limits[0][0] == 2048 and 55 < limits[0][1] <= 60 and limits[0][2]     # limits and a Stop
    assert load_settings().scene_ai == {'model_id': 'writer', 'max_tokens': 2048, 'timeout_s': 60}
    assert str(page.ai_stop_button['state']) == 'disabled' and str(page.ai_button['state']) == 'normal'
    logged = [e[1] for e in app.log_entries if e[2] == 'scene']
    assert any('asking "writer"' in t and 'at most 2048 tokens' in t and 'after 60 s' in t for t in logged)
    # Stop: the running request is told to stop, and the page says so
    started = threading.Event()

    def slow_complete(url, key, model, messages, timeout=0, max_tokens=0, cancel=None, on_progress=None):
        started.set()
        assert cancel.wait(5)
        from pishock_bridge.hub.scene_ai import SceneAIError
        raise SceneAIError('The model was stopped: stopped by you after 0 s. Nothing keeps running on your server.')
    monkeypatch.setattr('pishock_bridge.hub.scene_ai.openwebui_complete', slow_complete)
    page.ai_write()
    assert started.wait(3) and str(page.ai_stop_button['state']) == 'normal'
    page.ai_write()                                        # a second click while running does nothing
    page.ai_stop()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and page._ai_cancel is not None:
        pump(app.root, 50)
        app._drain()
    assert 'stopped by you' in page.ai_status.cget('text') and str(page.ai_button['state']) == 'normal'
    monkeypatch.setattr('pishock_bridge.hub.scene_ai.openwebui_complete', fake_complete)
    page.open_ai_scene(1)
    assert page.file_name.get() == 'Warm-up 2' and 'ready to play' in page.check.cget('text')
    assert 'Opossum' in page.steps_view.cget('text') and '→ 22 % over 30 s' in page.steps_view.cget('text')
    page.save_ai_scenes()
    folder = load_settings.__globals__['config_directory']() / 'scenes'
    assert (folder / 'Warm-up 1.json').exists() and (folder / 'Warm-up 2.json').exists()


def test_session_page_dry_run_and_typing_as_the_participant(window, monkeypatch):
    from pishock_bridge.dglab_connection import RememberedDevice
    from pishock_bridge.dglab_pawprint import PAWPRINT
    from pishock_bridge.session import conductor as conductor_module
    app = window
    hub = app.hub
    paws = {n: f"C0:00:00:00:02:0{n}" for n in (1, 2)}
    for n, address in paws.items():
        hub.ble_manager.devices[address] = RememberedDevice(address, PAWPRINT, f"Paw {n}")
        hub.dg_status[address] = "Connected"
    app.settings.pawprint = {a: {"color": n} for n, a in paws.items()}
    real = conductor_module.ScriptedConductor
    monkeypatch.setattr(conductor_module, "ScriptedConductor", lambda **kw: real(**{**kw, "latency_s": 0.05}))
    app.show_page('session')
    page = app.pages['session']
    page.rescan()
    page.dry_run()                                  # no Open WebUI set up: a dry run still starts
    pump(app.root, 800)
    assert hub.session is not None and hub.session.dry_run
    assert page.state_text.get().startswith("DRY RUN")
    assert "SESSION BRIEF" in page.screen.get("1.0", "end")
    hub.session.core.cfg.require_frames = False     # no real buttons here
    page.typed.set("hello there")
    page.send_typed()
    pump(app.root, 800)
    assert "participant: hello there" in page.screen.get("1.0", "end")
    # Diara's fourth test: answering the opening question froze the display. Answer it, and the page and the
    # display must keep up with the session afterwards.
    from pishock_bridge.session.actions import Event
    deadline = time.monotonic() + 5
    while not (hub.session_status() or {}).get("question_open") and time.monotonic() < deadline:
        pump(app.root, 50)
    assert hub.session_status()["question_open"] == "Are you ready to begin?"
    hub.session.feed_threadsafe(Event("button", {"label": "B2", "pressed": True}))
    pump(app.root, 150)
    hub.session.feed_threadsafe(Event("button", {"label": "B2", "pressed": False}))
    deadline = time.monotonic() + 6
    while "answer" not in page.result_text.get() and time.monotonic() < deadline:
        pump(app.root, 100)
    assert page.result_text.get().startswith("Last results: answer Are you ready to begin? pass")
    if page.display is not None and not page.display.closed:
        assert "Are you ready" not in page.display.todo.cget("text")     # the display moved on too
    page.hotkey("end")
    deadline = time.monotonic() + 5
    while hub.session.thread.is_alive() and time.monotonic() < deadline:
        pump(app.root, 50)


def test_dry_run_with_late_answers(window, monkeypatch):
    from pishock_bridge.dglab_connection import RememberedDevice
    from pishock_bridge.dglab_pawprint import PAWPRINT
    app, hub = window, window.hub
    for n in (1, 2):
        address = f"C0:00:00:00:03:0{n}"
        hub.ble_manager.devices[address] = RememberedDevice(address, PAWPRINT, f"Paw {n}")
        hub.dg_status[address] = "Connected"
        app.settings.pawprint[address] = {"color": n}
    seen = {}
    monkeypatch.setattr(hub, "start_dry_run", lambda **kw: seen.update(kw) or {})
    page = app.pages['session']
    page.rescan()
    page.dry_late.set(True)
    page.dry_run()
    assert seen == {"late_every": 4}


def test_session_display_shows_what_to_do_the_tone_word_the_line_and_the_buttons(window):
    from pishock_bridge.ui.session_display import SessionDisplay, screen_choices
    app = window
    assert [v for v, _l in screen_choices(app.root)][:3] == ['auto', 'window', 'off']
    display = SessionDisplay(app.root, 'window')
    try:
        base = {'state': 'RUNNING', 'session_s': 125, 'phase': 'Phase 1', 'display': ['phase'],
                'tone': 'scold', 'line': {'text': 'Forty percent. Slower.', 'tone': 'scold', 'spoken': True},
                'levels': {'estim-a': 15, 'vibe-a': 30}, 'cuts': 1, 'next_checkin_s': 61,
                'game': 'Count', 'game_left_s': 40, 'game_describe': 'Press B2 exactly 12 times.',
                'buttons': [{'label': 'B1', 'name': 'Paw red', 'role': 'STOP. Always.', 'connected': True,
                             'held': False},
                            {'label': 'B2', 'name': 'Paw blue', 'role': 'press: Count', 'connected': False,
                             'held': True}]}
        display.show(base)
        pump(app.root, 50)
        assert display.clock.cget('text') == '02:05' and display.state.cget('text') == 'RUNNING'
        assert display.badge.cget('text') == 'SCOLD'                               # the word, not only a colour
        assert display.line.cget('text') == 'Forty percent. Slower.' and display.line_note.cget('text') == ''
        assert 'Count' in display.todo.cget('text') and 'Press B2 exactly 12 times.' in display.todo.cget('text')
        assert display.extra.cget('text') == 'Phase 1'
        cells = display._button_cells
        assert 'B1  Paw red' in cells['B1'][1].cget('text') and cells['B1'][2].cget('text') == 'STOP. Always.'
        assert cells['B2'][3].cget('text') == 'HELD DOWN'
        assert display.checkin.cget('text') == 'Next check-in 01:01' and display.cuts.cget('text') == 'Cuts: 1'
        for tone, word in (('praise', 'PRAISE'), ('cold', 'COLD'), ('playful', 'PLAYFUL'), ('ooc', 'BRIDGE')):
            display.show({**base, 'line': {'text': 'x', 'tone': tone, 'spoken': True}})
            assert display.badge.cget('text').startswith(word)
        display.show({**base, 'line': {'text': 'a ' * 30, 'tone': 'tease', 'spoken': False,
                                       'note': 'too long to be spoken: shown here only'}})
        assert 'too long to be spoken' in display.line_note.cget('text')
        lines = [{'text': 'One.', 'tone': 'praise'}, {'text': 'Two.', 'tone': 'scold'}, {'text': 'Three.', 'tone': 'tease'}]
        display.show({**base, 'lines': lines, 'line': lines[-1], 'game_progress': 'presses 7/12'})
        assert [l.cget('text') for l in display.older] == ['PRAISE:  One.', 'SCOLD:  Two.']   # older two, dimmed
        assert display.line.cget('text') == 'Three.' and 'PRESSES 7/12' in display.todo.cget('text')
        display.show({**base, 'checkin_open': True, 'next_checkin_s': None})
        assert 'Press B2 now' in display.todo.cget('text') and display.checkin.cget('text') == 'CHECK-IN: PRESS B2'
        display.show({**base, 'state': 'STOPPED', 'stop_reason': 'B1 pressed', 'game': None})
        text = display.todo.cget('text')
        assert 'STOPPED (B1 pressed)' in text and '"continue"' in text and '"end"' in text
        display.show({**base, 'state': 'SETUP', 'game': None})
        assert 'Press B2 when you are ready' in display.todo.cget('text')
        display.mic(-35.0)
        assert display.mic_text.cget('text') == 'Microphone -35 dB'
        # step 2: cards, yes/no questions, what was heard, the microphone check before opening
        assert 'Say "ready"' in display.todo.cget('text')
        display.show({**base, 'state': 'SETUP', 'game': None, 'mic_confirmed': True})
        assert display.todo.cget('text').startswith('Microphone OK.')
        card = {'text': 'Hands flat.', 'state': 'ready', 'rule': "Don't press B2 for 30 seconds.", 'progress': '',
                'left_s': None, 'game': None, 'result': None}
        display.show({**base, 'game': None, 'card': card})
        text = display.todo.cget('text')
        assert 'Hands flat.' in text and "Don't press B2" in text and 'PRESS B2 WHEN READY' in text
        display.show({**base, 'game': None, 'card': {**card, 'state': 'checking', 'left_s': 12,
                                                     'progress': '12 s left'}})
        assert display.todo.cget('text').startswith('CARD   00:12 left')
        display.show({**base, 'game': None, 'card': {**card, 'state': 'done',
                                                     'result': {'result': 'pass', 'why': '30 s kept'}}})
        assert display.todo.cget('text') == 'CARD: PASS\n30 s kept'
        display.show({**base, 'card': {**card, 'state': 'game', 'text': 'Count them for me.'}})
        assert 'Press B2 exactly 12 times.' in display.todo.cget('text') and 'Count them' in display.todo.cget('text')
        display.show({**base, 'question_open': 'Did you move?', 'yesno': True, 'yesno_presses': 1,
                      'heard': {'text': 'yes', 'how': 'answer: yes'}})
        text = display.todo.cget('text')
        assert 'Did you move?' in text and 'B2 once = YES, twice = NO' in text and 'pressed 1' in text
        assert display.heard.cget('text') == 'Heard: "yes"  →  answer: yes'
        display.show({**base, 'mic_confirmed': False})
        assert display.heard.cget('text') == 'Microphone not confirmed: answer on B2'
        display.show({**base, 'game': None, 'title': {'name': 'Count', 'describe': 'Press B2 exactly 12 times.',
                                                       'seconds': 60}})
        assert display.todo.cget('text') == 'NEXT: Count   (01:00)\nPress B2 exactly 12 times.\nPRESS B2 WHEN READY'
        # the shocker, and quick taps
        display.show({**base, 'pulse': {'name': 'shock', 'connected': False, 'last': None}})
        assert display.pulse.cget('text') == 'SHOCK: NOT CONNECTED'
        display.show({**base, 'pulse': {'name': 'shock', 'connected': True,
                                        'last': {'intensity': 10, 'seconds': 0.3, 'result': 'delivered', 'ago_s': 2}}})
        assert display.pulse.cget('text') == 'SHOCK: 10 % 0.3 s, 2 s ago, delivered'
        tap = dict(base['buttons'][0], held=False, pressed_ago=0.1)
        display.show({**base, 'buttons': [tap]})
        assert display._button_cells['B1'][3].cget('text') == 'PRESSED'
    finally:
        display.close()
    assert display.closed
    display.show({'state': 'RUNNING'})                       # after closing: ignored, no error



def test_a_page_error_never_stops_other_updates(window):
    app = window
    seen = []
    app.on('probe', lambda: 1 / 0)
    app.on('probe', lambda: seen.append(1))
    app.emit('probe')
    app.emit('probe')
    assert seen == [1, 1]
    assert sum('ZeroDivisionError' in e[1] for e in app.log_entries) == 1     # logged once, not every time


def test_card_and_answer_results_never_stop_the_session_page_or_the_display(window):
    # Found in Diara's fourth test: the dry run judged her first answer, the Session page's result line expected
    # every result to be a game (KeyError: 'game'), and the display stopped updating right after the start.
    from pishock_bridge.ui.pages.session import result_label
    app = window
    page = app.pages['session']
    shown = []
    page._feed_display = lambda snap: shown.append(snap)
    results = [{'game': 'Count', 'grade': 'pass'},
               {'what': 'card', 'card': 'Hands flat…', 'result': 'pass', 'by': 'measured'},
               {'what': 'answer', 'question': 'Ready?', 'answer': 'yes', 'result': 'pass', 'by': 'Master'}]
    snap = {'state': 'RUNNING', 'session_s': 5, 'minutes': 30, 'levels': {}, 'results': results}
    page.on_session('session.state', snap)
    assert shown == [snap]
    assert page.result_text.get() == 'Last results: Count pass, card Hands flat… pass, answer Ready? pass'
    assert result_label({'what': 'answer', 'result': 'miss'}) == 'answer miss'
    page.show = lambda s: 1 / 0                      # even a broken page never holds up the display
    try:
        page.on_session('session.state', snap)
    except ZeroDivisionError:
        pass
    assert len(shown) == 2

