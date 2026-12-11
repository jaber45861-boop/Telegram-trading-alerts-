"""Process-local observation history.

Strategies need a short series of snapshots, not a single reading. The existing
market layer fetches current pairs only, so TON ZERO keeps a bounded ring buffer
per token inside the process that owns the scheduler (or the API process when
signals are refreshed on demand).

Consequences, stated plainly:
* History is not shared across processes; a freshly started agent needs a few
  polls before strategies have enough observations to speak.
* The buffer is bounded, so it never grows with uptime.
"""

from __future__ import annotations

import threading
from collections import deque
from typing import Iterable

from ..market.models import PairSnapshot

DEFAULT_MAX_PER_TOKEN = 12


class ObservationHistory:
    def __init__(self, max_per_token: int = DEFAULT_MAX_PER_TOKEN) -> None:
        self.max_per_token = max(2, int(max_per_token))
        self._buffers: dict[str, deque[PairSnapshot]] = {}
        self._lock = threading.Lock()

    def add(self, snapshot: PairSnapshot) -> None:
        key = snapshot.token_address_key
        with self._lock:
            buffer = self._buffers.get(key)
            if buffer is None:
                buffer = deque(maxlen=self.max_per_token)
                self._buffers[key] = buffer
            buffer.append(snapshot)

    def extend(self, snapshots: Iterable[PairSnapshot]) -> None:
        for snapshot in snapshots:
            self.add(snapshot)

    def get(self, token_key: str) -> tuple[PairSnapshot, ...]:
        with self._lock:
            buffer = self._buffers.get(token_key)
            return tuple(buffer) if buffer else ()

    def size(self, token_key: str) -> int:
        with self._lock:
            buffer = self._buffers.get(token_key)
            return len(buffer) if buffer else 0

    def tokens(self) -> list[str]:
        with self._lock:
            return sorted(self._buffers)

    def clear(self) -> None:
        with self._lock:
            self._buffers.clear()
