"""Read-only DG-LAB Bluetooth Low Energy discovery and comparison diagnostics.

No pairing, GATT connection, or output commands. In particular, device addresses
of unrelated nearby BLE equipment are only used transiently to compare two
local scans. They are never printed to the log or transmitted externally.
"""
from __future__ import annotations
from dataclasses import dataclass, field

KNOWN_NAMES = {
    "47L127": "Opossum vibration controller (V1)",
    "47L121": "DG-LAB Coyote e-stim 3.0",
    "47L1203": "DG-LAB Pawprint button sensor",   # V1.1
    "47L1201": "DG-LAB Pawprint button sensor",   # V1.0 (update firmware in the DG-LAB app)
    "47L1240": "DG-LAB Civet edging sensor",
    "D-LAB ESTIM01": "DG-LAB Coyote e-stim 2.0",
    "D-LAB ": "DG-LAB Coyote e-stim 2.0",
    "DG-LAB ESTIM01": "DG-LAB Coyote e-stim 2.0",
}

# The Coyote V2 custom service has a distinctive manufacturer UUID.
# The 180C service of Coyote V3 / Opossum is NOT unique to DG-LAB.
COYOTE_V2_SERVICE = "955a180b-0fe2-f5aa-a094-84b8d4f3e8ad"
POSSIBLE_V3_OPOSSUM_SERVICE = "0000180c-0000-1000-8000-00805f9b34fb"


@dataclass(frozen=True)
class FoundDevice:
    name: str
    address: str
    device_type: str


@dataclass(frozen=True)
class BLEObservation:
    # Address is used only to compare two scans, not displayed/logged.
    address: str
    name: str
    rssi: int | None
    service_uuids: tuple[str, ...]
    candidate_reason: str = ""


@dataclass(frozen=True)
class ScanReport:
    matched: list[FoundDevice]
    total_visible: int
    other_names: list[str]
    unnamed_count: int
    observations: list[BLEObservation] = field(default_factory=list)


def identify_device(name: str | None) -> str | None:
    if not name:
        return None
    clean = name.strip().upper()
    for prefix, device_type in KNOWN_NAMES.items():
        if clean.startswith(prefix):
            return device_type
    return None


def _uuid(value: object) -> str:
    """Normalize 16-bit or expanded UUIDs to Bleak-style lowercase strings."""
    value = str(value).strip().lower()
    if value.startswith("0x"):
        value = value[2:]
    if len(value) == 4 and all(ch in "0123456789abcdef" for ch in value):
        return f"0000{value}-0000-1000-8000-00805f9b34fb"
    return value


def classify_advertisement(uuids: tuple[str, ...]) -> str:
    if COYOTE_V2_SERVICE in uuids:
        return "Coyote V2 service UUID (candidate)"
    if POSSIBLE_V3_OPOSSUM_SERVICE in uuids:
        return "0x180C service (possibly Coyote V3/Opossum; not unique)"
    return ""


def compare_scans(off_scan: ScanReport, on_scan: ScanReport) -> list[BLEObservation]:
    """Return new BLE addresses observed when the user's controller is on.

    New addresses are *candidates*, not confirmed DG-LAB devices. Other BLE
    devices may start advertising in between scans, and some use rotating IDs.
    """
    baseline = {obs.address for obs in off_scan.observations}
    new = [obs for obs in on_scan.observations if obs.address not in baseline]
    return sorted(new, key=lambda obs: (-(obs.rssi if obs.rssi is not None else -999), obs.name))


def summarize_observation(obs: BLEObservation) -> str:
    """Privacy-preserving line with no device address or raw manufacturer data."""
    name = obs.name or "Unnamed"
    strength = f"{obs.rssi} dBm" if obs.rssi is not None else "signal unknown"
    services = ", ".join(obs.service_uuids[:3]) if obs.service_uuids else "not advertised"
    reason = f"; {obs.candidate_reason}" if obs.candidate_reason else ""
    return f"{name} | RSSI {strength} | services {services}{reason}"


async def diagnose_dglab(timeout: float = 15, scanner=None) -> ScanReport:
    """Read BLE advertisements, retaining all candidates for comparison.

    A device's public name can be absent even when visible. BLE scan results
    alone cannot confirm that a device implements the DG-LAB GATT protocol.
    """
    if not 1 <= timeout <= 30:
        raise ValueError("Scan timeout must be 1–30 seconds")
    if scanner is None:
        from bleak import BleakScanner
        scanner = BleakScanner
    try:
        observed = await scanner.discover(timeout=timeout, return_adv=True)
    except TypeError as exc:
        if "return_adv" not in str(exc):
            raise
        observed = await scanner.discover(timeout=timeout)

    entries = observed.values() if isinstance(observed, dict) else ((d, None) for d in observed)
    matched: list[FoundDevice] = []
    observations: list[BLEObservation] = []
    other_names: set[str] = set()
    unnamed_count = 0
    seen: set[str] = set()
    for idx, (device, advertisement) in enumerate(entries):
        address = str(getattr(device, "address", "") or "")
        # Use an artificial scan-specific key for backend stubs with no address.
        unique_key = address or f"<unknown-{idx}>"
        if unique_key in seen:
            continue
        seen.add(unique_key)
        primary_name = str(getattr(device, "name", "") or "").strip()
        advertised_name = str(getattr(advertisement, "local_name", "") or "").strip()
        name = advertised_name or primary_name
        uuids = tuple(sorted({_uuid(s) for s in (getattr(advertisement, "service_uuids", None) or [])}))
        signal = getattr(advertisement, "rssi", None)
        if signal is None:
            signal = getattr(device, "rssi", None)
        try:
            signal = int(signal) if signal is not None else None
        except (ValueError, TypeError):
            signal = None
        model = identify_device(advertised_name) or identify_device(primary_name)
        reason = model or classify_advertisement(uuids)
        observations.append(BLEObservation(unique_key, name, signal, uuids, reason))
        if model:
            matched.append(FoundDevice(name, address, model))
        elif name:
            other_names.add(name)
        else:
            unnamed_count += 1
    matched.sort(key=lambda d: (d.device_type, d.address))
    return ScanReport(matched, len(seen), sorted(other_names), unnamed_count, observations)


async def scan_dglab(timeout: float = 8, scanner=None) -> list[FoundDevice]:
    """Backward-compatible name-based result list for existing integrations."""
    return (await diagnose_dglab(timeout, scanner=scanner)).matched
