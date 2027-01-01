"""How much every Bluetooth device sends and receives, and what was going on just before a link dropped.

Counting only: nothing here is ever sent to a device. All links share one adapter, so a drop is described with
what the OTHER links did and whether the bridge was searching for a device at that moment.
"""
from __future__ import annotations

import threading
import time
from collections import deque

WINDOW_S = 10.0
_lock = threading.Lock()
_links: dict[str, "Traffic"] = {}        # address -> its counters, while connected
_search = {"who": "", "since": 0.0, "until": -1e9}


class Traffic:
    def __init__(self, label: str):
        self.label = label
        self.began = time.monotonic()
        self.sent = self.got = 0
        self.last_got = self.began
        self._recent: deque = deque()        # [whole second, sent, received]

    def _count(self, sent: int, got: int) -> None:
        now = time.monotonic()
        with _lock:
            self.sent += sent
            self.got += got
            if got:
                self.last_got = now
            second = int(now)
            if not self._recent or self._recent[-1][0] != second:
                self._recent.append([second, 0, 0])
                while self._recent[0][0] < second - WINDOW_S:
                    self._recent.popleft()
            self._recent[-1][1] += sent
            self._recent[-1][2] += got

    def out(self) -> None:
        self._count(1, 0)

    def into(self) -> None:
        self._count(0, 1)

    def rate(self) -> tuple[float, float]:
        """(sent, received) a second over the last ten seconds."""
        now = time.monotonic()
        with _lock:
            rows = [r for r in self._recent if r[0] > now - WINDOW_S]
        span = max(1.0, min(WINDOW_S, now - self.began))
        return round(sum(r[1] for r in rows) / span, 1), round(sum(r[2] for r in rows) / span, 1)


def link_up(address: str, label: str) -> Traffic:
    traffic = Traffic(label)
    with _lock:
        _links[address.upper()] = traffic
    return traffic


def link_down(address: str) -> dict | None:
    """The link is gone: what it and the others did in the last seconds. None when it wasn't up."""
    now = time.monotonic()
    with _lock:
        traffic = _links.pop(address.upper(), None)
        others = list(_links.values())
        searching = _search["who"] if _search["since"] > _search["until"] or now - _search["until"] < 5 else ""
    if traffic is None:
        return None
    sent, got = traffic.rate()
    return {"device": traffic.label, "up_s": round(now - traffic.began), "sent_s": sent, "got_s": got,
            "silent_s": round(now - traffic.last_got, 1), "searching_for": searching,
            "others": {o.label: list(o.rate()) for o in others}}


def searching(label: str) -> None:
    with _lock:
        _search.update(who=label, since=time.monotonic())


def search_over() -> None:
    with _lock:
        _search["until"] = time.monotonic() + 1e-6


def now() -> dict:
    """label -> [sent, received] a second, for every link that is up."""
    with _lock:
        links = list(_links.values())
    return {t.label: list(t.rate()) for t in links}


def describe(drop: dict) -> str:
    total = drop["sent_s"] + drop["got_s"] + sum(sum(r) for r in drop["others"].values())
    others = ", ".join(f"{k} {a:g}/{b:g}" for k, (a, b) in drop["others"].items()) or "none"
    return (f"link lost after {drop['up_s']} s. Last 10 s, messages a second sent/received: "
            f"{drop['sent_s']:g}/{drop['got_s']:g}; other links: {others}; all together {total:.0f}. "
            + (f"The bridge was searching for {drop['searching_for']}." if drop["searching_for"]
               else "The bridge wasn't searching for anything.")
            + (f" Battery {drop['battery']} %." if drop.get("battery") is not None else ""))
