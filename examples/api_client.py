"""Minimal client for the bridge's WebSocket API (see docs/API.md).

Lists the outputs, ramps one output up and down, and prints Pawprint events
until you press Ctrl+C. Levels are released automatically when it exits.

    pip install websockets
    python examples/api_client.py --token <token> --output dglab:AA:BB:CC:DD:EE:FF:A
"""
from __future__ import annotations

import argparse
import asyncio
import itertools
import json

import websockets


class Bridge:
    def __init__(self, ws):
        self.ws = ws
        self.ids = itertools.count(1)
        self.pending: dict[int, asyncio.Future] = {}
        self.reader = asyncio.create_task(self._read())

    async def _read(self):
        async for raw in self.ws:
            message = json.loads(raw)
            if message.get('type') == 'event':
                print(f"event  {message['topic']}: {message['data']}")
            elif message.get('id') in self.pending:
                self.pending.pop(message['id']).set_result(message)

    async def request(self, type_: str, **fields) -> dict:
        request_id = next(self.ids)
        future = asyncio.get_running_loop().create_future()
        self.pending[request_id] = future
        await self.ws.send(json.dumps({'id': request_id, 'type': type_, **fields}))
        reply = await asyncio.wait_for(future, 10)
        if not reply.get('ok'):
            print(f'refused {type_}: {reply.get("error")}')
        return reply


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--url', default='ws://127.0.0.1:54830')
    parser.add_argument('--token', required=True, help='from the Control page')
    parser.add_argument('--output', help='an output ID to ramp (Control page → Copy IDs)')
    args = parser.parse_args()

    async with websockets.connect(args.url) as ws:
        await ws.send(json.dumps({'type': 'hello', 'token': args.token, 'name': 'api_client.py',
                                  'subscribe': ['pawprint.*', 'scene.*']}))
        hello = json.loads(await ws.recv())
        if not hello.get('ok'):
            raise SystemExit(f'Refused: {hello.get("error")}')
        print(f"Connected to bridge {hello['version']} as {hello['source']}")
        for output in hello['outputs']:
            print(f"  {'✓' if output['allowed'] else '·'} {output['id']:<40} {output['name']}")
        for sensor in hello['sensors']:
            print(f"  ◉ {sensor['id']:<40} {sensor['name']} ({'connected' if sensor['connected'] else 'offline'})")

        bridge = Bridge(ws)
        if args.output:
            for level in [*range(0, 55, 5), *range(50, -5, -5)]:
                await bridge.request('output.set', output=args.output, level=level)
                await asyncio.sleep(0.3)
        print('Listening for events (Ctrl+C to quit)…')
        await bridge.reader


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
