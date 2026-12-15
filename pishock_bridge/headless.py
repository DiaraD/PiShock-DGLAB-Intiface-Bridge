"""Run the bridge without a window: ``python main.py --headless``.

Uses the same settings as the app (set things up there first: shockers,
DG-LAB pairing, "Allow external control", API/OSC). Logs go to the console
and to bridge.log. Stop with Ctrl+C.
"""
from __future__ import annotations

import argparse
import queue
import sys
import time

from . import __version__
from .hub import Hub
from .hub.core import append_log_file
from .hub.scenes import load_scene_file
from .models import config_directory, load_settings_or_default


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='PiShock-Intiface-Bridge --headless',
                                     description='Run the bridge without a window.')
    parser.add_argument('--headless', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--pishock', action='store_true',
                        help='connect to PiShock with the saved key (also done when "Connect at launch" is on)')
    parser.add_argument('--play', metavar='SCENE', help='play a scene from the scenes folder once ready')
    parser.add_argument('--quiet', action='store_true', help='only warnings and errors on the console')
    args = parser.parse_args(argv)

    settings, warning = load_settings_or_default()
    hub = Hub(settings)
    events = hub.bus.subscribe()

    def say(text, source='hub', level='info'):
        append_log_file(text, source)
        if level != 'info' or not args.quiet:
            print(f'{time.strftime("%H:%M:%S")} [{source}] {text}', flush=True)

    say(f'PiShock · DG-LAB Bridge {__version__} (headless). Settings: {config_directory()}')
    if warning:
        say(warning, level='warn')
    hub.start()
    server = hub.ensure_server(force=True)
    if not (settings.api_enabled or settings.osc_enabled or settings.http_enabled):
        say('API, HTTP and OSC are all off (turn them on in the app under Control); '
            'only Intiface and --play scenes will work', level='warn')

    if args.pishock or settings.pishock_autoconnect:
        key = ''
        if sys.platform == 'win32':
            try:
                from .credentials import load_api_key
                key = load_api_key()
            except Exception:
                say('The saved PiShock API key could not be decrypted; enter it in the app', level='error')
        if key and settings.username:
            hub.connect_pishock(key)
            say('Connecting to PiShock…', source='pishock')
        else:
            say('No saved PiShock username/key; PiShock stays off', source='pishock', level='warn')

    pending_scene = args.play
    started = time.monotonic()
    try:
        while True:
            hub.pump()
            while True:
                try:
                    topic, data = events.get_nowait()
                except queue.Empty:
                    break
                if topic == 'hub.log':
                    say(data['text'], data.get('source', 'hub'), data.get('level', 'info'))
                elif topic == 'pishock.state' or topic == 'pishock.broker':
                    say(f'PiShock: {data["text"] if isinstance(data, dict) else data}', 'pishock')
                elif topic == 'dglab.device-status':
                    say(f'{data[0]}: {data[1]}', 'dglab')
                elif topic == 'dglab.status':
                    say(str(data), 'dglab')
                elif topic in ('pishock.log', 'pishock.error', 'pishock.command'):
                    text = data['text'] if isinstance(data, dict) else str(data)
                    say(text, 'pishock', 'error' if topic == 'pishock.error' else 'info')
                elif topic == 'scene.error':
                    say(f'Scene "{data["name"]}" step {data["step"]}: {data["error"]}', 'scene', 'error')
            # Give Bluetooth a moment before a scene that needs the devices
            if pending_scene and time.monotonic() - started > 3:
                try:
                    server.call(server.player.play(load_scene_file(pending_scene))).result(timeout=3)
                except Exception as exc:
                    say(f'Could not play "{pending_scene}": {exc}', 'scene', 'error')
                pending_scene = None
            time.sleep(0.1)
    except KeyboardInterrupt:
        say('Stopping… (no PiShock STOP is sent)')
    finally:
        hub.shutdown(wait=2.5)
        if hub.stopping_thread:
            hub.stopping_thread.join(timeout=4)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
