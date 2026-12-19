"""Graphics memory in use, for a readout: the voice model and a local AI model share the card, and when its
memory runs out Windows spills into normal memory and everything slows to a crawl.

Read from ``nvidia-smi`` (installed with the NVIDIA driver) in a background thread every few seconds; the
latest value is kept, so a caller never waits. Without an NVIDIA card the readout simply says nothing."""
from __future__ import annotations

import subprocess
import threading
import time


def read_vram(timeout: float = 3.0) -> tuple[int, int] | None:
    """(used MB, total MB) of the first NVIDIA card, or None."""
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        done = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total",
                               "--format=csv,noheader,nounits"], capture_output=True, text=True,
                              timeout=timeout, creationflags=flags)
        used, total = (int(float(x)) for x in done.stdout.strip().splitlines()[0].split(","))
        return used, total
    except Exception:
        return None


class VramMonitor:
    def __init__(self, every_s: float = 5.0, reader=read_vram):
        self.every_s, self.reader = every_s, reader
        self.value: tuple[int, int] | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True, name="VRAM")
            self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            self.value = self.reader()
            if self.value is None and self.reader is read_vram:
                return                      # no NVIDIA card or driver tool: stop asking
            self._stop.wait(self.every_s)

    def stop(self) -> None:
        self._stop.set()

    def text(self) -> str:
        if self.value is None:
            return ""
        used, total = self.value
        share = used / total if total else 0
        warn = "  - nearly full: expect stalls" if share >= 0.92 else ""
        return f"Graphics memory {used / 1024:.1f} / {total / 1024:.1f} GB ({share:.0%}){warn}"
