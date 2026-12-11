"""Scheduler-specific signal service.

Problem this solves
-------------------
Several users may watch the same token. The scheduler fetches that pair once per
run and then calls ``SignalService.generate_for_token`` once per watcher, and
each call appends the snapshot to the shared observation buffer. By the second
watcher the buffer already contains the *current* snapshot, so strategies would
receive it twice (once as history, once as the current reading) and could fire
differently for identical market data — an order-dependent result.

The fix is local to the evaluation input: history entries whose observation time
is not strictly older than the current snapshot are dropped before scoring.
Overriding ``_evaluate`` instead of rewriting the buffer keeps this thread-safe,
because nothing shared is mutated and the on-demand API path (one user per call)
is unaffected.
"""

from __future__ import annotations

from typing import Any, Sequence

from ..market.models import PairSnapshot
from ..risk.engine import RiskAssessment
from ..signals.service import SignalService
from ..strategies.models import Signal


class SchedulerSignalService(SignalService):
    """``SignalService`` with deterministic, order-independent history."""

    def _evaluate(
        self,
        snapshot: PairSnapshot,
        previous: Sequence[PairSnapshot],
        assessment: RiskAssessment,
        user_id: str,
        now: int,
    ) -> tuple[list[Signal], list[dict[str, str]]]:
        current_ts = int(snapshot.observed_at)
        older = tuple(item for item in previous if int(item.observed_at) < current_ts)
        return super()._evaluate(snapshot, older, assessment, user_id, now)


def build_scheduler_service(**kwargs: Any) -> SchedulerSignalService:
    return SchedulerSignalService(**kwargs)


__all__ = ["SchedulerSignalService", "build_scheduler_service"]
