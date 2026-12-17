"""External control: local WebSocket JSON API, OSC over UDP and the scene player.

Everything runs on one asyncio loop in its own thread ("BridgeExternal"),
started by the hub. API and OSC are off by default; when on they listen on
127.0.0.1 only, unless "Allow LAN" is ticked. The API needs a token. Outputs
must have "Allow external control" on to be driven at all. Protocol: see
docs/API.md.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import re
import secrets
import socket
import threading
import time

import websockets

from .. import __version__
from .ids import OutputId, norm_address, parse_sensor, sensor_id
from .osc import OSCError, decode, encode_message
from .scenes import SceneError, ScenePlayer, list_scene_files, load_scene_file

QUIET_TOPICS = ('dglab.output-frame', 'pawprint.raw', 'pawprint.heartbeat', 'hear.level', 'session.state', 'civet.pressure')   # 10 Hz streams: only when asked for
MAX_MESSAGE = 512_000
HELLO_TIMEOUT = 5.0
REFRESH_SECONDS = 0.5     # keep held PiShock vibration levels fresh
HTTP_MAX_BODY = 512_000


def new_token() -> str:
    return secrets.token_urlsafe(18)


def jsonable(topic: str, data):
    """Bus payloads → JSON-friendly dicts for API clients."""
    if isinstance(data, dict):
        return data
    if topic == 'dglab.device-status':
        return {'device': norm_address(data[0]), 'state': data[1]}
    if topic == 'dglab.output-state':
        return {'device': norm_address(data[0]), 'note': data[1]}
    if topic == 'dglab.output-frame':
        address, frame = data
        return {'device': norm_address(address),
                'channels': {ch: {'level': frame[ch].get('level')} for ch in ('A', 'B') if ch in frame}}
    if topic == 'dglab.intiface-state':
        return {'output': f'dglab:{norm_address(data[0])}:{data[1]}', 'state': data[2]}
    if topic == 'dglab.remembered':
        return {'device': norm_address(data.address), 'kind': data.kind, 'name': data.label}
    return {'text': str(data)}


class Held:
    """Levels one source currently holds, for vibration refresh and timeouts."""
    def __init__(self):
        self.levels: dict[str, tuple[float, float]] = {}   # output -> (percent, last update)

    def set(self, output: str, percent: float):
        if percent > 0:
            self.levels[output] = (percent, time.monotonic())
        else:
            self.levels.pop(output, None)


class ExternalServer:
    def __init__(self, hub):
        self.hub = hub
        self.loop: asyncio.AbstractEventLoop | None = None
        self.thread: threading.Thread | None = None
        self.ready = threading.Event()
        self.player: ScenePlayer | None = None
        self.api_task = self.osc_task = None
        self.api_config = self.osc_config = self.http_config = None
        self.api_port = self.osc_port = self.http_port = None    # actual bound ports
        self.api_error = self.osc_error = self.http_error = ''
        self.http_server = None
        self.clients: dict[str, dict] = {}       # source -> {'name', 'peer', 'since'}
        self.held: dict[str, Held] = {}          # source -> Held
        self.osc_transport = None
        self.osc_out: socket.socket | None = None
        self._counter = itertools.count(1)
        self._main_task = None

    # ------------------------------------------------------------------ thread
    def start(self):
        def run():
            self.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self.loop)
            self.player = ScenePlayer(self.hub)
            self._main_task = self.loop.create_task(self._main())
            self.ready.set()
            try:
                self.loop.run_until_complete(self._main_task)
            except asyncio.CancelledError:
                pass
            finally:
                self.loop.run_until_complete(self.loop.shutdown_asyncgens())
                self.loop.close()
        self.thread = threading.Thread(target=run, daemon=True, name='BridgeExternal')
        self.thread.start()
        self.ready.wait(timeout=2)

    def stop(self, wait: float = 3.0):
        if not self.loop or not self.thread or not self.thread.is_alive():
            return
        future = self.call(self._shutdown())
        try:
            future.result(timeout=wait)
        except Exception:
            pass
        self.thread.join(timeout=wait)

    def call(self, coroutine):
        """Run a coroutine on the server loop from any thread → concurrent future."""
        if not self.loop or self.loop.is_closed():
            coroutine.close()
            raise ConnectionError('External control is not running')
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop)

    def reconfigure(self):
        if self.loop and not self.loop.is_closed():
            try:
                self.loop.call_soon_threadsafe(self._apply_config)
            except RuntimeError:
                pass

    async def _main(self):
        self._apply_config()
        refresher = asyncio.create_task(self._refresh_loop())
        try:
            await asyncio.Event().wait()
        finally:
            refresher.cancel()

    async def _shutdown(self):
        if self.player:
            await self.player.stop('stopped (bridge closing)')
        await self._stop_api()
        await self._stop_http()
        self._stop_osc()
        for source in list(self.held):
            self.hub.release(source)
        if self._main_task:
            self._main_task.cancel()

    # ------------------------------------------------------------------ config
    def _apply_config(self):
        s = self.hub.settings
        host = '0.0.0.0' if s.allow_lan else '127.0.0.1'
        api = (host, s.api_port, s.api_token) if s.api_enabled else None
        if api != self.api_config:
            self.api_config = api
            asyncio.ensure_future(self._restart_api())
        http = (host, s.http_port) if s.http_enabled else None
        if http != self.http_config:
            self.http_config = http
            asyncio.ensure_future(self._restart_http())
        osc = (host, s.osc_listen_port, s.osc_send_host, s.osc_send_port) if s.osc_enabled else None
        if osc != self.osc_config:
            self.osc_config = osc
            asyncio.ensure_future(self._restart_osc())

    def status(self) -> dict:
        return {'api': {'enabled': self.api_config is not None, 'port': self.api_port, 'error': self.api_error,
                        'clients': [dict(c, source=src) for src, c in self.clients.items()]},
                'osc': {'enabled': self.osc_config is not None, 'port': self.osc_port, 'error': self.osc_error},
                'http': {'enabled': self.http_config is not None, 'port': self.http_port, 'error': self.http_error},
                'scene': self.player.status() if self.player else {'playing': False}}

    def _status_changed(self):
        self.hub.bus.publish('hub.server', self.status())

    # ------------------------------------------------------------------ API
    async def _stop_api(self):
        task, self.api_task = self.api_task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.api_port = None

    async def _restart_api(self):
        await self._stop_api()
        self.api_error = ''
        if self.api_config is not None:
            started = asyncio.get_running_loop().create_future()
            self.api_task = asyncio.create_task(self._serve_api(self.api_config, started))
            try:
                await started
            except Exception as exc:
                self.api_error = f'Could not listen on port {self.api_config[1]}: {exc}'
                self.hub.log(self.api_error, source='api', level='error')
        self._status_changed()

    async def _serve_api(self, config, started):
        host, port, _token = config
        try:
            async with websockets.serve(self._client, host, port, max_size=MAX_MESSAGE) as server:
                sockets = getattr(server, 'sockets', None) or []
                self.api_port = sockets[0].getsockname()[1] if sockets else port
                started.set_result(True)
                where = 'this PC and your network' if host == '0.0.0.0' else 'this PC only'
                self.hub.log(f'API listening on ws://{"127.0.0.1" if host != "0.0.0.0" else host}:'
                             f'{self.api_port} ({where})', source='api')
                await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not started.done():
                started.set_exception(exc)

    async def _client(self, conn, *_legacy):
        source = f'api:{next(self._counter)}'
        peer = getattr(conn, 'remote_address', None)
        try:
            raw = await asyncio.wait_for(conn.recv(), HELLO_TIMEOUT)
            hello = json.loads(raw)
        except (asyncio.TimeoutError, ValueError, TypeError):
            await conn.close(4001, 'Send {"type": "hello", "token": ...} first')
            return
        token = self.hub.settings.api_token
        if (not isinstance(hello, dict) or hello.get('type') != 'hello' or not token
                or not secrets.compare_digest(str(hello.get('token', '')), token)):
            await self._send(conn, {'id': hello.get('id') if isinstance(hello, dict) else None,
                                    'type': 'hello', 'ok': False, 'error': 'Wrong or missing token'})
            await conn.close(4003, 'Wrong token')
            self.hub.log('API: refused a client with a wrong token', source='api', level='warn')
            return
        name = re.sub(r'[^\w .\-()]', '', str(hello.get('name', 'client')))[:40] or 'client'
        self.clients[source] = {'name': name, 'peer': str(peer[0]) if peer else '', 'since': time.time()}
        self.held[source] = Held()
        topics = [t for t in hello.get('subscribe', ['*']) if isinstance(t, str)] if isinstance(
            hello.get('subscribe', ['*']), list) else ['*']
        events, sink = self.hub.bus.subscribe_async(asyncio.get_running_loop())
        state = {'topics': topics}
        self.hub.log(f'API client "{name}" connected', source='api')
        self._status_changed()
        pusher = asyncio.create_task(self._push_events(conn, events, state))
        try:
            await self._send(conn, {'id': hello.get('id'), 'type': 'hello', 'ok': True, 'version': __version__,
                                    'source': source, **self.hub.snapshot(), 'scene': self.player.status()})
            async for raw in conn:
                if isinstance(raw, bytes):
                    continue
                reply = await self._request(source, raw, state)
                if reply is not None:
                    await self._send(conn, reply)
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            pusher.cancel()
            self.hub.bus.unsubscribe(sink)
            await self._forget_source(source)
            self.clients.pop(source, None)
            self.hub.log(f'API client "{name}" disconnected; its levels were released', source='api')
            self._status_changed()

    async def _forget_source(self, source: str):
        self.held.pop(source, None)
        self.hub.release(source)
        self.hub.clear_patterns(source)
        if self.player and self.player.playing and self.player.owner == source:
            await self.player.stop('stopped (its API client disconnected)')

    async def _send(self, conn, message: dict):
        await conn.send(json.dumps(message, default=str, separators=(',', ':')))

    async def _push_events(self, conn, events: asyncio.Queue, state):
        while True:
            topic, data = await events.get()
            if not self._wants(state['topics'], topic):
                continue
            try:
                await self._send(conn, {'type': 'event', 'topic': topic, 'data': jsonable(topic, data)})
            except websockets.exceptions.ConnectionClosed:
                return
            except Exception:
                continue

    @staticmethod
    def _wants(topics, topic: str) -> bool:
        for pattern in topics:
            if pattern == topic or (pattern.endswith('*') and topic.startswith(pattern[:-1])
                                    and (pattern != '*' or topic not in QUIET_TOPICS)):
                return True
        return False

    async def _request(self, source: str, raw: str, state) -> dict | None:
        try:
            message = json.loads(raw)
            if not isinstance(message, dict):
                raise ValueError('Send a JSON object')
        except ValueError as exc:
            return {'type': 'error', 'ok': False, 'error': f'Bad JSON: {exc}'}
        kind, mid = message.get('type'), message.get('id')
        try:
            result = await self.handle(source, kind, message, state)
            return {'id': mid, 'type': kind, 'ok': True, **(result or {})}
        except (ValueError, LookupError, PermissionError, ConnectionError, SceneError, TimeoutError) as exc:
            return {'id': mid, 'type': kind, 'ok': False, 'error': str(exc) or type(exc).__name__}
        except Exception as exc:  # never kill the connection on a bad request
            return {'id': mid, 'type': kind, 'ok': False, 'error': f'Internal error: {exc}'}

    async def handle(self, source: str, kind, message: dict, state=None) -> dict:
        """One request (API, and OSC through the same paths). Raises on refusal."""
        hub = self.hub
        if kind == 'ping':
            return {'time': time.time()}
        if kind in ('devices.list', 'snapshot'):
            return hub.snapshot()
        if kind == 'patterns.list':
            from ..dglab_patterns import BASIC_PATTERNS, official_for
            return {'basic': list(BASIC_PATTERNS),
                    'coyote': [{'pattern': w.key, 'name': w.name} for w in official_for('coyote')],
                    'opossum': [{'pattern': w.key, 'name': w.name} for w in official_for('opossum')]}
        if kind == 'subscribe':
            topics = message.get('topics', ['*'])
            if not isinstance(topics, list) or not all(isinstance(t, str) for t in topics):
                raise ValueError('"topics" must be a list of strings')
            if state is not None:
                state['topics'] = topics
            return {'topics': topics}
        if kind == 'output.set':
            result = hub.set_level(message.get('output'), source, message.get('level'))
            self._hold(source, result['output'], result['level'])
            return result
        if kind == 'output.pulse':
            return await self.pulse(source, message.get('output'), message.get('intensity', message.get('level')),
                                    message.get('seconds'))
        if kind == 'output.pattern':
            return hub.set_pattern(message.get('output'), source, message.get('pattern'), message.get('amplitude'))
        if kind == 'output.release':
            output = message.get('output')
            if output:
                public = OutputId.parse(output).public
                hub.release(source, public)
                self._hold(source, public, 0)
            else:
                hub.release(source)
                self.held.get(source, Held()).levels.clear()
            return {}
        if kind == 'pishock.stop':
            # Stopping is always allowed (no "Allow external control" needed).
            future = hub.pishock_stop(message.get('output'), reason=f'{source} request')
            try:
                stopped = await asyncio.wait_for(asyncio.wrap_future(future), timeout=6)
            except asyncio.TimeoutError:
                raise TimeoutError('PiShock did not answer in time') from None
            return {'stopped': stopped}
        if kind == 'stop.all':
            # Same as "Release all external": every API/OSC/scene level, the scene, and a PiShock STOP.
            hub.release_all_external()
            return {}
        if kind == 'session.status':
            return self.hub.session_status()
        if kind == 'session.stop':          # always allowed: stopping is never gated
            return self.hub.session_hotkey('stop')
        if kind == 'play.speak':
            return self.hub.play_speak(message.get('text'), message.get('tone', 'neutral'), message.get('voice'))
        if kind == 'play.prepare':
            return self.hub.play_prepare(message.get('lines'), message.get('voice'), message.get('takes'))
        if kind == 'play.bank':
            return self.hub.play_bank(message.get('action', 'list'), message.get('voice'), message.get('speech'))
        if kind == 'play.stop':
            return self.hub.play_stop()
        if kind == 'play.voice':
            return self.hub.play_voice(message.get('name'))
        if kind == 'play.metronome':
            options = {k: message[k] for k in ('bpm', 'beats', 'seconds', 'accent_every') if k in message}
            return self.hub.play_metronome(message.get('action', 'start'), **options)
        if kind == 'play.countdown':
            options = {k: message[k] for k in ('start', 'interval_s', 'voice') if k in message}
            return self.hub.play_countdown(message.get('action', 'start'), **options)
        if kind == 'play.output':
            return self.hub.play_output(message.get('mode'))
        if kind == 'play.sound':
            return self.hub.play_sound(message.get('name'))
        if kind == 'play.mic':
            return self.hub.play_mic(message.get('action', 'state'))
        if kind == 'play.status':
            return self.hub.play_status()
        if kind == 'sensor.light':
            return hub.sensor_light(message.get('sensor'), str(message.get('color', 'off')), message.get('blink'),
                                    str(message.get('speed', 'slow')))
        if kind == 'sensor.zero':
            return hub.sensor_zero(message.get('sensor'))
        if kind in ('sensor.calibrate', 'sensor.test'):
            address = parse_sensor(message.get('sensor'))
            action = message.get('action', 'start')
            if action == 'start':
                run = 'calibrate' if kind == 'sensor.calibrate' else {'prompted': 'test', 'leak': 'leak'}.get(
                    message.get('test', 'prompted'))
                if run is None:
                    raise ValueError('"test" must be "prompted" or "leak"')
                return hub.civet_start(address, run, float(message.get('minutes', 0) or 0))
            if action in ('stop', 'cancel'):
                return hub.civet_stop(address, cancel=action == 'cancel')
            raise ValueError('"action" must be start, stop or cancel')
        if kind == 'sensor.settings':
            return hub.civet_apply(parse_sensor(message.get('sensor')), str(message.get('sensitivity', 'medium')),
                                   bool(message.get('adaptive', True)))
        if kind == 'scene.list':
            return {'scenes': list_scene_files()}
        if kind == 'scene.play':
            scene = message.get('scene')
            if isinstance(scene, str):
                scene = load_scene_file(scene)
            elif scene is None and message.get('name'):
                scene = load_scene_file(str(message['name']))
            owner = source if message.get('stop_on_disconnect', True) and source.startswith('api:') else None
            return await self.player.play(scene, owner=owner)
        if kind == 'scene.stop':
            await self.player.stop('stopped')
            return self.player.status()
        if kind == 'scene.status':
            return self.player.status()
        if kind == 'scene.signal':
            self.player.signal(str(message.get('name', '')))
            return {}
        if kind == 'emit':   # let one client tell the others something (e.g. scene tools)
            hub.bus.publish('client.event', {'from': source, 'name': str(message.get('name', ''))[:80],
                                             'data': message.get('data')})
            return {}
        raise ValueError(f'Unknown request type: {kind!r}')

    def _hold(self, source: str, output: str, percent: float):
        held = self.held.setdefault(source, Held())
        held.set(output, percent)

    async def pulse(self, source: str, output_text, intensity, seconds) -> dict:
        output = self.hub.check_output(output_text)
        if intensity is None or seconds is None:
            raise ValueError('A pulse needs "intensity" (0–100) and "seconds"')
        intensity, seconds = float(intensity), float(seconds)
        if not 0 <= intensity <= 100:
            raise ValueError('Intensity must be 0–100')
        if output.family == 'pishock':
            future = self.hub.pishock_pulse(output, intensity, seconds)
            try:
                sent, text = await asyncio.wait_for(asyncio.wrap_future(future), timeout=6)
            except asyncio.TimeoutError:
                raise TimeoutError('PiShock did not answer in time') from None
            if not sent:
                raise ConnectionError(text)
            return {'output': output.public, 'sent': True, 'text': text}
        if not 0 < seconds <= 60:
            raise ValueError('Pulse length must be 0–60 s')
        pulse_source = f'{source}:pulse'
        self.hub.set_level(output.public, pulse_source, intensity)

        async def end():
            await asyncio.sleep(seconds)
            self.hub.release(pulse_source, output.public)
        asyncio.ensure_future(end())
        return {'output': output.public, 'sent': True}

    async def _refresh_loop(self):
        """Keep PiShock vibration fresh while a live client holds it; apply the OSC hold time."""
        while True:
            await asyncio.sleep(REFRESH_SECONDS)
            now = time.monotonic()
            hold = float(self.hub.settings.osc_hold_seconds or 0)
            for source, held in list(self.held.items()):
                for output, (percent, stamp) in list(held.levels.items()):
                    if source in ('osc', 'http') and hold > 0 and now - stamp > hold:
                        held.levels.pop(output, None)
                        try:
                            self.hub.release(source, output)
                        except Exception:
                            pass
                        continue
                    if source == 'http' and hold <= 0:
                        continue   # no live connection to vouch for it: one PiShock command only
                    if output.startswith('pishock:') and output.endswith(':vibration'):
                        try:
                            self.hub.set_level(output, source, percent)
                        except Exception:
                            held.levels.pop(output, None)

    # ------------------------------------------------------------------ HTTP
    async def _stop_http(self):
        server, self.http_server = self.http_server, None
        if server is not None:
            server.close()
            await server.wait_closed()
        self.http_port = None

    async def _restart_http(self):
        await self._stop_http()
        self.http_error = ''
        if self.http_config is not None:
            host, port = self.http_config
            try:
                self.http_server = await asyncio.start_server(self._http_client, host, port,
                                                              limit=HTTP_MAX_BODY + 8192)
                self.http_port = self.http_server.sockets[0].getsockname()[1]
                self.held.setdefault('http', Held())
                self.hub.log(f'HTTP API listening on http://{"127.0.0.1" if host != "0.0.0.0" else host}:'
                             f'{self.http_port}', source='api')
            except OSError as exc:
                self.http_error = f'Could not listen on port {port}: {exc}'
                self.hub.log(self.http_error, source='api', level='error')
        self._status_changed()

    async def _http_client(self, reader, writer):
        status, payload = 400, {'ok': False, 'error': 'Bad request'}
        try:
            head = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 5)
            lines = head.decode('latin-1').split('\r\n')
            method, target, _version = lines[0].split(' ', 2)
            headers = {}
            for line in lines[1:]:
                if ':' in line:
                    key, value = line.split(':', 1)
                    headers[key.strip().lower()] = value.strip()
            length = int(headers.get('content-length', '0') or 0)
            if length > HTTP_MAX_BODY or length < 0:
                status, payload = 413, {'ok': False, 'error': 'Body too large'}
            else:
                body = await asyncio.wait_for(reader.readexactly(length), 5) if length else b''
                status, payload = await self._http_route(method.upper(), target, headers, body)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError):
            pass
        except Exception as exc:   # never let one bad request kill the listener
            status, payload = 500, {'ok': False, 'error': f'Internal error: {exc}'}
        data = json.dumps(payload, default=str).encode()
        reason = {200: 'OK', 400: 'Bad Request', 401: 'Unauthorized', 404: 'Not Found',
                  405: 'Method Not Allowed', 413: 'Payload Too Large', 500: 'Internal Server Error'}.get(status, 'OK')
        try:
            writer.write(f'HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\n'
                         f'Content-Length: {len(data)}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n'
                         .encode() + data)
            await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()

    async def _http_route(self, method: str, target: str, headers: dict, body: bytes) -> tuple[int, dict]:
        path = target.split('?', 1)[0].rstrip('/') or '/'
        token = self.hub.settings.api_token
        given = headers.get('authorization', '')
        given = given[7:].strip() if given.lower().startswith('bearer ') else headers.get('x-bridge-token', '')
        if not token or not secrets.compare_digest(given, token):
            return 401, {'ok': False, 'error': 'Send the token as "Authorization: Bearer <token>"'}
        if path == '/v1/status':
            if method != 'GET':
                return 405, {'ok': False, 'error': 'Use GET'}
            return 200, {'ok': True, **self.hub.snapshot(), 'scene': self.player.status()}
        if not path.startswith('/v1/'):
            return 404, {'ok': False, 'error': 'Try GET /v1/status or POST /v1/request'}
        if method != 'POST':
            return 405, {'ok': False, 'error': 'Use POST with a JSON body'}
        try:
            message = json.loads(body or b'{}')
            if not isinstance(message, dict):
                raise ValueError('Send a JSON object')
        except ValueError as exc:
            return 400, {'ok': False, 'error': f'Bad JSON: {exc}'}
        kind = message.get('type') if path == '/v1/request' else path[4:]
        if kind in ('subscribe', 'hello'):
            return 400, {'ok': False, 'error': 'Events need the WebSocket API'}
        try:
            result = await self.handle('http', kind, message)
            return 200, {'ok': True, 'type': kind, **(result or {})}
        except (ValueError, LookupError, PermissionError, ConnectionError, SceneError, TimeoutError) as exc:
            return 400, {'ok': False, 'type': kind, 'error': str(exc) or type(exc).__name__}

    # ------------------------------------------------------------------ OSC
    def _stop_osc(self):
        if self.osc_transport is not None:
            self.osc_transport.close()
            self.osc_transport = None
        if self.osc_task is not None:
            self.osc_task.cancel()
            self.osc_task = None
        if self.osc_out is not None:
            self.osc_out.close()
            self.osc_out = None
        self.osc_port = None
        if 'osc' in self.held:
            self.held.pop('osc')
            self.hub.release('osc')
            self.hub.clear_patterns('osc')

    async def _restart_osc(self):
        self._stop_osc()
        self.osc_error = ''
        if self.osc_config is not None:
            host, port, send_host, send_port = self.osc_config
            server = self

            class Protocol(asyncio.DatagramProtocol):
                def datagram_received(self, data, addr):
                    server._osc_packet(data, addr)
            try:
                transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                    Protocol, local_addr=(host, port))
                self.osc_transport = transport
                self.osc_port = transport.get_extra_info('sockname')[1]
                self.held['osc'] = Held()
                if send_port:
                    self.osc_out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    self.osc_out.setblocking(False)
                    self.osc_task = asyncio.create_task(self._osc_sender((send_host, send_port)))
                self.hub.log(f'OSC listening on UDP {self.osc_port}'
                             + (f', sending to {send_host}:{send_port}' if send_port else ''), source='osc')
            except OSError as exc:
                self.osc_error = f'Could not listen on UDP {port}: {exc}'
                self.hub.log(self.osc_error, source='osc', level='error')
        self._status_changed()

    def _osc_packet(self, data: bytes, addr):
        try:
            messages = decode(data)
        except OSCError:
            return
        for address, args in messages:
            asyncio.ensure_future(self._osc_message(address, args))

    @staticmethod
    def _osc_percent(args) -> float:
        if not args:
            raise ValueError('needs a value')
        value = args[0]
        if value is True or value is False:
            return 100.0 if value else 0.0
        if isinstance(value, float):
            return max(0.0, min(1.0, value)) * 100
        if isinstance(value, int):
            return float(max(0, min(100, value)))
        raise ValueError('value must be a number or bool')

    @staticmethod
    def _osc_address(text: str) -> str:
        address = text.replace('-', ':').upper()
        if len(address) == 12 and ':' not in address:
            address = ':'.join(address[i:i + 2] for i in range(0, 12, 2))
        return address

    @staticmethod
    def _osc_output(parts: list[str]) -> str:
        """['pishock', hub, shocker, mode] or ['dglab', ADDRESS, ch] → public id."""
        if parts and parts[0] == 'dglab' and len(parts) == 3:
            address = parts[1].replace('-', ':').upper()
            if len(address) == 12 and ':' not in address:
                address = ':'.join(address[i:i + 2] for i in range(0, 12, 2))
            return f'dglab:{address}:{parts[2].upper()}'
        return ':'.join(parts)

    async def _osc_message(self, address: str, args: list):
        parts = [p for p in address.split('/') if p]
        try:
            if parts[:2] == ['avatar', 'parameters'] and len(parts) == 3:
                target = self.hub.settings.osc_avatar_map.get(parts[2])
                if not target:
                    return
                await self._osc_set(target, self._osc_percent(args))
            elif not parts or parts[0] != 'bridge':
                return
            elif parts[1] in ('pishock', 'dglab'):
                await self._osc_set(self._osc_output(parts[1:]), self._osc_percent(args))
            elif parts[1] == 'pulse':
                if len(args) < 2:
                    raise ValueError('pulse needs intensity (0–100 or 0–1 float) and seconds')
                await self.pulse('osc', self._osc_output(parts[2:]), self._osc_percent(args[:1]), float(args[1]))
            elif parts[1] == 'pattern':
                pattern = args[0] if args and isinstance(args[0], str) and args[0] else None
                self.hub.set_pattern(self._osc_output(parts[2:]), 'osc', pattern)
            elif parts[1] == 'release':
                self.hub.release('osc')
                self.held.get('osc', Held()).levels.clear()
            elif parts[1] == 'stop':
                if not args or args[0] not in (False, 0, 0.0):    # buttons send False on release
                    self.hub.release_all_external()
            elif parts[1:3] == ['scene', 'play'] and args and isinstance(args[0], str):
                await self.player.play(load_scene_file(args[0]))
            elif parts[1:3] == ['scene', 'stop']:
                if not args or args[0] not in (False, 0, 0.0):
                    await self.player.stop('stopped')
            elif parts[1:3] == ['scene', 'signal'] and args:
                self.player.signal(str(args[0]))
            elif parts[1:3] == ['sensor', 'light'] and len(parts) == 4 and args:
                self.hub.sensor_light(sensor_id(self._osc_address(parts[3])), str(args[0]),
                                      str(args[1]) if len(args) > 1 and args[1] else None)
            elif parts[1:3] == ['sensor', 'zero'] and len(parts) == 4:
                self.hub.sensor_zero(sensor_id(self._osc_address(parts[3]), 'civet'))
            elif parts[1:3] == ['sensor', 'calibrate'] and len(parts) == 4:
                if not args or args[0] not in (False, 0, 0.0):
                    self.hub.civet_start(self._osc_address(parts[3]), 'calibrate')
        except (ValueError, LookupError, PermissionError, ConnectionError, SceneError, TimeoutError, IndexError) as exc:
            self._osc_complaint(address, exc)

    _last_complaint: dict = {}

    def _osc_complaint(self, address, exc):
        now = time.monotonic()
        if now - self._last_complaint.get(address, 0) > 10:   # rate-limit log spam from 60 Hz senders
            self._last_complaint[address] = now
            self.hub.log(f'OSC {address}: {exc}', source='osc', level='warn')

    async def _osc_set(self, output: str, percent: float):
        result = self.hub.set_level(output, 'osc', percent)
        self._hold('osc', result['output'], result['level'])

    def _osc_send(self, target, address: str, *args):
        if self.osc_out is None:
            return
        try:
            self.osc_out.sendto(encode_message(address, *args), target)
        except (OSError, OSCError):
            pass

    async def _osc_sender(self, target):
        """Forward sensor and scene events as OSC (for VRChat, TouchDesigner, …)."""
        events, sink = self.hub.bus.subscribe_async(asyncio.get_running_loop())
        try:
            while True:
                topic, data = await events.get()
                if topic.startswith('civet.') and isinstance(data, dict):
                    base = '/bridge/civet/' + data['sensor'].split(':', 1)[1].replace(':', '')
                    if topic == 'civet.pressure' and data.get('kpa') is not None:
                        self._osc_send(target, base + '/pressure', float(data['kpa']))
                        if data.get('level') is not None:
                            self._osc_send(target, base + '/level', max(0.0, min(1.0, float(data['level']) / 100)))
                    elif topic in ('civet.calibrate', 'civet.test', 'civet.leak'):
                        text = data.get('prompt') or {'done': 'Done', 'failed': 'Failed'}.get(data.get('phase'), '')
                        if text:
                            self._osc_send(target, base + '/prompt', str(text))
                    elif topic in ('civet.squeeze', 'civet.relax'):
                        self._osc_send(target, base + '/squeeze', topic == 'civet.squeeze')
                    elif topic == 'civet.status' and data.get('battery') is not None:
                        self._osc_send(target, base + '/battery', int(data['battery']))
                elif topic.startswith('pawprint.') and isinstance(data, dict):
                    base = '/bridge/pawprint/' + data['sensor'].split(':', 1)[1].replace(':', '')
                    if topic == 'pawprint.gesture':
                        self._osc_send(target, base + '/gesture', str(data.get('gesture', '')))
                    elif topic == 'pawprint.tilt':
                        self._osc_send(target, base + '/tilted', bool(data.get('tilted')))
                    elif topic == 'pawprint.button':
                        self._osc_send(target, base + '/button', bool(data.get('pressed')))
                    elif topic == 'pawprint.motion':
                        self._osc_send(target, base + '/moving', bool(data.get('moving')))
                    elif topic == 'pawprint.status' and data.get('battery') is not None:
                        self._osc_send(target, base + '/battery', int(data['battery']))
                    elif topic == 'pawprint.raw':
                        self._osc_send(target, base + '/acceleration', float(data.get('acceleration', 0)))
                elif topic == 'scene.state':
                    self._osc_send(target, '/bridge/scene/playing', bool(data.get('playing')))
                elif topic == 'scene.step':
                    self._osc_send(target, '/bridge/scene/step', int(data.get('step', 0)))
                elif topic == 'scene.event':
                    self._osc_send(target, '/bridge/scene/event', str(data.get('name', '')))
        finally:
            self.hub.bus.unsubscribe(sink)
