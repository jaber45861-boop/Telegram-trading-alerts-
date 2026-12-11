"""Market service: provider registry + TON pair selection.

Kept free of HTTP/UI concerns so the same layer can serve the API, the (future)
scheduler and backtests.
"""

from __future__ import annotations

import logging
from typing import Iterable, Protocol

from ..errors import NotFoundError, ProviderError, ValidationError
from ..money import ZERO
from ..ton import address_key, parse_ton_address
from .dexscreener import DexScreenerProvider, FetchResult
from .models import PairSnapshot

LOG = logging.getLogger("ton_zero.market")


class MarketProvider(Protocol):
    name: str

    def fetch_token_pairs(self, address: str) -> FetchResult: ...


class MarketService:
    def __init__(self, providers: Iterable[MarketProvider] | None = None,
                 max_pair_age_seconds: int = 300) -> None:
        self.providers: tuple[MarketProvider, ...] = tuple(
            providers if providers is not None else [DexScreenerProvider()]
        )
        if not self.providers:
            raise ValueError("at least one market provider is required")
        self.max_pair_age_seconds = max_pair_age_seconds

    # ------------------------------------------------------------------ helpers

    def provider_names(self) -> list[str]:
        return [provider.name for provider in self.providers]

    def _validated_key(self, address: str) -> str:
        return parse_ton_address(address).raw

    # ------------------------------------------------------------------- public

    def get_snapshot(self, address: str) -> PairSnapshot:
        """Return the deepest-liquidity TON pair for a jetton address."""
        key = self._validated_key(address)
        collected: list[PairSnapshot] = []
        failures: list[str] = []

        for provider in self.providers:
            try:
                result = provider.fetch_token_pairs(address)
            except ProviderError as error:
                failures.append(f"{provider.name}:{error.kind}")
                LOG.warning("provider failure provider=%s kind=%s", provider.name, error.kind)
                continue
            # A provider is only trusted for pairs that resolve to the requested asset.
            collected.extend(
                snapshot for snapshot in result.pairs if snapshot.token_address_key == key
            )

        if not collected:
            if failures and len(failures) == len(self.providers):
                raise ProviderError(
                    "تعذر الحصول على بيانات السوق الآن. أعد المحاولة لاحقاً.",
                    kind="unavailable",
                    provider=",".join(self.provider_names()),
                    status=503,
                )
            raise NotFoundError(
                "لم يُعثر على زوج تداول TON مؤكد لهذا العنوان. لن نعرض بيانات غير مؤكدة.",
                code="pair_not_found",
            )

        best = max(
            collected,
            key=lambda snapshot: (
                snapshot.liquidity_usd if snapshot.liquidity_usd is not None else ZERO,
                snapshot.volume_usd.get("h24") or ZERO,
                snapshot.pair_address,
            ),
        )
        return best

    def get_snapshot_safe(self, address: str) -> tuple[PairSnapshot | None, str | None]:
        """Non-raising variant used for portfolio marking."""
        try:
            return self.get_snapshot(address), None
        except (ValidationError, NotFoundError, ProviderError) as error:
            return None, getattr(error, "code", "error")

    def normalize_key(self, address: str) -> str:
        return address_key(address)
