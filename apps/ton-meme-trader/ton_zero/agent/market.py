"""Rate-limit preserving market adapter for the agent.

``MarketService.get_snapshot`` collapses every provider failure into
``kind="unavailable"`` when no pair is found, which hides an HTTP 429 from the
scheduler: the agent would retry with backoff instead of pausing dispatch.

This thin subclass repeats the same provider-selection rules (validate the
address, keep only pairs whose token key matches, prefer the deepest liquidity)
but preserves ``kind="rate_limited"`` so the scheduler can react correctly.
Nothing else about market data changes: no values are invented, and a missing
pair is still a 404-style ``NotFoundError``.
"""

from __future__ import annotations

import logging

from ..errors import NotFoundError, ProviderError
from ..money import ZERO
from ..market.service import MarketService

LOG = logging.getLogger("ton_zero.agent")


class RateAwareMarketService(MarketService):
    def get_snapshot(self, address: str):
        key = self._validated_key(address)
        collected = []
        failures: list[str] = []
        rate_limited: ProviderError | None = None

        for provider in self.providers:
            try:
                result = provider.fetch_token_pairs(address)
            except ProviderError as error:
                failures.append(f"{provider.name}:{error.kind}")
                LOG.warning(
                    "provider failure provider=%s kind=%s", provider.name, error.kind
                )
                if error.kind == "rate_limited" and rate_limited is None:
                    rate_limited = error
                continue
            collected.extend(
                snapshot for snapshot in result.pairs if snapshot.token_address_key == key
            )

        if not collected:
            if rate_limited is not None:
                raise ProviderError(
                    "مزود السوق يحدّ الطلبات الآن (429).",
                    kind="rate_limited",
                    provider=",".join(self.provider_names()),
                    retry_after=rate_limited.retry_after,
                    status=429,
                )
            if failures and len(failures) == len(self.providers):
                raise ProviderError(
                    "تعذر الحصول على بيانات السوق الآن. أعد المحاولة لاحقاً.",
                    kind="unavailable",
                    provider=",".join(self.provider_names()),
                    status=503,
                )
            raise NotFoundError(
                "لم يُعثر على زوج تداول TON مؤكد لهذا العنوان.",
                code="pair_not_found",
            )

        return max(
            collected,
            key=lambda snapshot: (
                snapshot.liquidity_usd if snapshot.liquidity_usd is not None else ZERO,
                snapshot.volume_usd.get("h24") or ZERO,
                snapshot.pair_address,
            ),
        )


__all__ = ["RateAwareMarketService"]
