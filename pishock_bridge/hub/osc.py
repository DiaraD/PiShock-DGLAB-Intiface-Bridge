"""Minimal OSC 1.0 encoder/decoder (messages and bundles), no dependencies."""
from __future__ import annotations

import struct


class OSCError(ValueError):
    pass


def _pad(data: bytes) -> bytes:
    return data + b'\0' * (4 - len(data) % 4)


def _read_string(packet: bytes, pos: int) -> tuple[str, int]:
    end = packet.find(b'\0', pos)
    if end < 0:
        raise OSCError('Unterminated string')
    text = packet[pos:end].decode('utf-8', 'replace')
    return text, (end + 4) & ~3


def encode_message(address: str, *args) -> bytes:
    tags, payload = ',', b''
    for value in args:
        if value is True:
            tags += 'T'
        elif value is False:
            tags += 'F'
        elif value is None:
            tags += 'N'
        elif isinstance(value, int):
            tags += 'i'
            payload += struct.pack('>i', value)
        elif isinstance(value, float):
            tags += 'f'
            payload += struct.pack('>f', value)
        elif isinstance(value, str):
            tags += 's'
            payload += _pad(value.encode('utf-8'))
        else:
            raise OSCError(f'Unsupported OSC argument: {value!r}')
    return _pad(address.encode('utf-8')) + _pad(tags.encode()) + payload


def decode(packet: bytes, depth: int = 0) -> list[tuple[str, list]]:
    """Return [(address, args), ...]; bundles are flattened (timetags ignored)."""
    if depth > 4:
        raise OSCError('Bundles nested too deeply')
    if packet.startswith(b'#bundle\0'):
        messages, pos = [], 16
        while pos + 4 <= len(packet):
            (size,) = struct.unpack_from('>i', packet, pos)
            pos += 4
            if size <= 0 or pos + size > len(packet):
                raise OSCError('Bad bundle element size')
            messages += decode(packet[pos:pos + size], depth + 1)
            pos += size
        return messages
    if not packet.startswith(b'/'):
        raise OSCError('Not an OSC message')
    address, pos = _read_string(packet, 0)
    if pos >= len(packet):
        return [(address, [])]
    tags, pos = _read_string(packet, pos)
    if not tags.startswith(','):
        raise OSCError('Missing type tags')
    args = []
    try:
        for tag in tags[1:]:
            if tag == 'i':
                args.append(struct.unpack_from('>i', packet, pos)[0]); pos += 4
            elif tag == 'f':
                args.append(struct.unpack_from('>f', packet, pos)[0]); pos += 4
            elif tag == 'd':
                args.append(struct.unpack_from('>d', packet, pos)[0]); pos += 8
            elif tag == 'h':
                args.append(struct.unpack_from('>q', packet, pos)[0]); pos += 8
            elif tag == 's':
                text, pos = _read_string(packet, pos)
                args.append(text)
            elif tag == 'T':
                args.append(True)
            elif tag == 'F':
                args.append(False)
            elif tag in 'NI':
                args.append(None)
            elif tag == 'b':
                (size,) = struct.unpack_from('>i', packet, pos)
                args.append(packet[pos + 4:pos + 4 + size]); pos += 4 + ((size + 3) & ~3)
            else:
                raise OSCError(f'Unsupported OSC type tag {tag!r}')
    except struct.error:
        raise OSCError('Truncated OSC message') from None
    return [(address, args)]
