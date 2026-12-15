"""Stable public identifiers for outputs and sensors.

Public ids (used by the API, OSC and scene files):
  pishock:<hub>:<shocker>:<vibration|beep|shock>
  dglab:<AA:BB:CC:DD:EE:FF>:<A|B>
  pawprint:<AA:BB:CC:DD:EE:FF>   (button sensor)
  civet:<AA:BB:CC:DD:EE:FF>      (edging/pressure sensor)

Settings keys (``Settings.external_enabled`` / ``intiface_models``) keep the
older scheme: "<hub>:<shocker>:<mode>" and "dg:<ADDRESS>:<A|B>".
"""
from __future__ import annotations

from dataclasses import dataclass

from ..models import MODES


def norm_address(address: str) -> str:
    return address.upper().replace('-', ':')


@dataclass(frozen=True)
class OutputId:
    family: str      # 'pishock' or 'dglab'
    device: str      # PiShock uid "hub:shocker" or DG-LAB BLE address
    channel: str     # PiShock mode or DG-LAB channel A/B

    @property
    def public(self) -> str:
        return f'{self.family}:{self.device}:{self.channel}'

    @property
    def settings_key(self) -> str:
        return (f'{self.device}:{self.channel}' if self.family == 'pishock'
                else f'dg:{self.device}:{self.channel}')

    @classmethod
    def parse(cls, text: str) -> 'OutputId':
        if not isinstance(text, str):
            raise ValueError('Output id must be a string')
        family, _, rest = text.partition(':')
        if family == 'pishock':
            parts = rest.split(':')
            if len(parts) != 3 or not all(p.isdigit() for p in parts[:2]) or parts[2] not in MODES:
                raise ValueError(f'Bad PiShock output id {text!r} (pishock:<hub>:<shocker>:<mode>)')
            return cls('pishock', f'{int(parts[0])}:{int(parts[1])}', parts[2])
        if family == 'dglab':
            address, _, channel = rest.rpartition(':')
            if channel not in ('A', 'B') or len(address) != 17:
                raise ValueError(f'Bad DG-LAB output id {text!r} (dglab:<address>:<A|B>)')
            return cls('dglab', norm_address(address), channel)
        raise ValueError(f'Unknown output id {text!r}')


def pishock_output(uid: str, mode: str) -> OutputId:
    return OutputId('pishock', uid, mode)


def dglab_output(address: str, channel: str) -> OutputId:
    return OutputId('dglab', norm_address(address), channel)


SENSOR_FAMILIES = ('pawprint', 'civet')


def sensor_id(address: str, family: str = 'pawprint') -> str:
    return f'{family}:{norm_address(address)}'


def parse_sensor(text: str) -> str:
    family, _, address = str(text).partition(':')
    if family not in SENSOR_FAMILIES or len(address) != 17:
        raise ValueError(f'Bad sensor id {text!r} (pawprint:<address> or civet:<address>)')
    return norm_address(address)
