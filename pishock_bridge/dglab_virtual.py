"""Two independently discoverable Intiface/Lovense-compatible channels for DG-LAB.

The WebSocket Device Manager sees one synthetic device per channel, with a
stable address and distinct model ID. Does not depend on PiShock broker status.

When the Intiface session for a channel ends (Intiface closed, crashed or the
socket dropped), the channel's *buffered input* is cleared to 0, exactly like
the PiShock side clears local input on disconnect. Nothing extra is sent: the
BLE writer simply continues its normal 100 ms frames with a zero level, instead
of replaying the last slider value indefinitely with nobody controlling it.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Callable

import websockets
from .intiface import decode_lovense_command
from .dglab_output import OPOSSUM, COYOTE3, COYOTE2
from .models import LOVENSE_MODELS

# Distinct labels in Intiface's standard device view (only compatibility names).
VIRTUAL_MODELS = {
    OPOSSUM: {'A': ('L', 'Ambi'), 'B': ('L', 'Ambi')},
    COYOTE3: {'A': ('W', 'Domi'), 'B': ('W', 'Domi')},
    COYOTE2: {'A': ('W', 'Domi'), 'B': ('W', 'Domi')},
}


def dg_virtual_address(address: str, channel: str) -> str:
    if channel not in ('A', 'B'):
        raise ValueError('Unknown DG-LAB channel')
    return hashlib.sha256(f'dglab-intiface-v1:{address.upper().replace("-", ":")}:{channel}'.encode()).hexdigest()[:12].upper()


async def dg_virtual_session(url: str, identity: str, kind: str, channel: str,
                             on_level, emit, *, reconnect_delay=3.0,
                             on_state: Callable[[str, str], None] | None = None,
                             model: str | None = None):
    """Run one virtual Intiface device for a DG-LAB channel until cancelled.

    ``on_state(channel, state)`` receives 'connecting', 'registered' or 'offline'.
    """
    if kind not in VIRTUAL_MODELS:
        raise NotImplementedError(f'No Intiface output device for {kind}')
    virtual_model, model_label = VIRTUAL_MODELS[kind][channel]
    if model in LOVENSE_MODELS:  # user-chosen "Shows as"
        virtual_model, model_label = model, LOVENSE_MODELS[model]
    address = dg_virtual_address(identity, channel)
    last_error = None

    def state(value: str):
        if on_state is not None:
            on_state(channel, value)

    try:
        while True:
            initialized = False
            state('connecting')
            try:
                async with websockets.connect(url, open_timeout=4, ping_interval=15,
                                              ping_timeout=8, max_size=8192) as ws:
                    await ws.send(json.dumps({'identifier': 'LVSDevice', 'address': address, 'version': 0}))
                    async for frame in ws:
                        if isinstance(frame, (bytes, str)) and 'DeviceType' in str(frame) and not initialized:
                            initialized = True
                            state('registered')
                            if last_error is not None:
                                emit(f'DG-LAB {channel} ({model_label}): registered with Intiface again')
                                last_error = None
                        reply, levels = decode_lovense_command(
                            frame, address, mode='vibration', model=virtual_model)
                        if reply:
                            await ws.send(reply.encode('ascii') if isinstance(reply, str) else reply)
                        if levels:
                            on_level(channel, levels[-1])
                    problem = f'Intiface closed (code {ws.close_code})'
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                problem = f'{type(exc).__name__} (Intiface DG-LAB connection)'
            finally:
                # Clear stale buffered input; see module docstring.
                on_level(channel, 0)
            state('offline')
            if problem != last_error:
                emit(f'DG-LAB {channel} ({model_label}): {problem}; DeviceType={initialized}; retry in {reconnect_delay:g}s')
                last_error = problem
            await asyncio.sleep(reconnect_delay)
    finally:
        state('offline')
