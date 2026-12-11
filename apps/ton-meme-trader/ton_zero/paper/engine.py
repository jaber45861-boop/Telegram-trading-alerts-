"""Simulated (paper) execution engine.

Fill assumptions — explicit and deterministic
---------------------------------------------
* Reference price is the last observed DexScreener ``priceUsd`` for the pair, and
  the snapshot must be no older than ``limits.max_price_age_seconds``.
* Buys pay adverse slippage: ``fill = reference * (1 + slippage_bps/10000)``.
* Sells receive adverse slippage: ``fill = reference * (1 - slippage_bps/10000)``.
* Fee is charged on the traded notional at ``fee_bps``.
* A buy's ``usd_amount`` is the total cash debit: the fee is taken out first and
  the remainder buys tokens, so ``quantity = (usd_amount - fee) / fill``.
* A sell's proceeds are ``quantity * fill`` minus the fee; realized PnL is
  ``proceeds - avg_cost * quantity`` where ``avg_cost`` includes buy fees.
* Liquidity, price impact and partial fills are **not** modelled beyond the
  configured slippage. A real DEX swap of this size could fill worse or not at
  all; that is why these numbers are labelled simulation.

No wallet, key, signature or transaction object ever enters this module.
"""

from __future__ import annotations

import datetime as _dt
import sqlite3
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Mapping

from ..errors import ConflictError, RiskLimitError, ValidationError
from ..limits import RiskLimits
from ..market.models import PairSnapshot
from ..money import ZERO, bps_ratio, dec, money_str, quant_qty, quant_usd, qty_str
from ..storage import Database

MIN_TRADE_USD = Decimal("1")
MAX_TRADE_USD = Decimal("100000")
MAX_ORDER_KEY_LENGTH = 80


@dataclass(frozen=True)
class AccountState:
    user_id: str
    cash: Decimal
    start_balance: Decimal


def utc_day_start(now: int) -> int:
    moment = _dt.datetime.fromtimestamp(int(now), tz=_dt.timezone.utc)
    return int(moment.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


class PaperEngine:
    def __init__(
        self,
        db: Database,
        limits: RiskLimits | None = None,
        *,
        fee_bps: int = 30,
        slippage_bps: int = 100,
        start_balance: Decimal = Decimal("1000"),
        clock=time.time,
    ) -> None:
        self.db = db
        self.limits = limits or RiskLimits()
        self.fee_bps = int(fee_bps)
        self.slippage_bps = int(slippage_bps)
        self.start_balance = quant_usd(dec(start_balance))
        self.clock = clock

    # ------------------------------------------------------------------ config

    def config(self) -> dict[str, Any]:
        return {
            "mode": "paper",
            "live_execution": "disabled",
            "fee_bps": self.fee_bps,
            "slippage_bps": self.slippage_bps,
            "start_balance_usd": str(self.start_balance),
            "limits": self.limits.as_dict(),
            "fill_model": {
                "reference_price": "last observed DexScreener priceUsd",
                "buy": "reference * (1 + slippage_bps/10000), fee deducted from cash first",
                "sell": "reference * (1 - slippage_bps/10000), fee deducted from proceeds",
                "max_price_age_seconds": self.limits.max_price_age_seconds,
                "price_impact_modelled": False,
            },
        }

    # ------------------------------------------------------------------- account

    def ensure_account(self, user_id: str, now: int | None = None) -> AccountState:
        reference = int(now if now is not None else self.clock())
        row = self.db.ensure_account(user_id, str(self.start_balance), reference)
        return AccountState(user_id=user_id, cash=dec(row["cash"]), start_balance=dec(row["start_balance"]))

    # ---------------------------------------------------------------------- buy

    def buy(
        self,
        user_id: str,
        snapshot: PairSnapshot,
        usd_amount: Decimal | str | int,
        *,
        order_key: str | None = None,
        strategy_id: str | None = None,
        signal_id: str | None = None,
        now: int | None = None,
    ) -> dict[str, Any]:
        reference = int(now if now is not None else self.clock())
        amount = quant_usd(dec(usd_amount))
        key = self._clean_order_key(order_key)
        self._assert_amount(amount)
        self._assert_tradeable(snapshot, reference)

        if amount > self.limits.max_position_usd:
            raise RiskLimitError(
                f"قيمة الصفقة تتجاوز الحد الأقصى للمركز ({self.limits.max_position_usd}$).",
                code="position_size_limit",
                details={"max_position_usd": str(self.limits.max_position_usd)},
            )

        self.ensure_account(user_id, reference)

        with self.db.transaction() as connection:
            if key:
                existing = self.db.find_order_by_key(connection, user_id, key)
                if existing is not None:
                    raise ConflictError(
                        "أمر مكرر: تم تنفيذ هذا الأمر التجريبي مسبقاً.",
                        details={"order_key": key, "order_id": existing["id"]},
                    )

            account = connection.execute(
                "SELECT * FROM accounts WHERE user_id = ?", (user_id,)
            ).fetchone()
            cash = dec(account["cash"])
            if amount > cash:
                raise RiskLimitError(
                    "الرصيد التجريبي غير كافٍ لهذه الصفقة.",
                    code="insufficient_balance",
                    details={"available_usd": str(cash), "requested_usd": str(amount)},
                )

            position = self.db.get_position(connection, user_id, snapshot.token_address_key)
            existing_cost = dec(position["cost_basis"]) if position is not None else ZERO
            if position is not None and existing_cost + amount > self.limits.max_position_usd:
                raise RiskLimitError(
                    "إجمالي المركز سيتجاوز الحد الأقصى المسموح للمركز الواحد.",
                    code="position_size_limit",
                    details={
                        "existing_cost_basis_usd": str(existing_cost),
                        "max_position_usd": str(self.limits.max_position_usd),
                    },
                )
            if position is None:
                open_positions = self.db.count_positions(connection, user_id)
                if open_positions >= self.limits.max_open_positions:
                    raise RiskLimitError(
                        "عدد المراكز المفتوحة وصل إلى الحد الأقصى.",
                        code="max_open_positions",
                        details={"open_positions": open_positions,
                                 "limit": self.limits.max_open_positions},
                    )

            cost_basis_total = dec(self.db.total_cost_basis(connection, user_id))
            equity = cash + cost_basis_total
            projected_exposure = cost_basis_total + amount
            if equity > ZERO and projected_exposure > equity * self.limits.max_exposure_pct:
                raise RiskLimitError(
                    "التعرض الإجمالي سيتجاوز الحد المسموح من رأس المال التجريبي.",
                    code="exposure_limit",
                    details={
                        "projected_exposure_usd": str(projected_exposure),
                        "max_exposure_usd": str(quant_usd(equity * self.limits.max_exposure_pct)),
                    },
                )

            realized_today = dec(self.db.realized_pnl_since(connection, user_id, utc_day_start(reference)))
            if realized_today <= -self.limits.max_daily_loss_usd:
                raise RiskLimitError(
                    "تم بلوغ حد الخسارة اليومية التجريبية؛ لا صفقات جديدة حتى اليوم التالي.",
                    code="daily_loss_limit",
                    details={"realized_today_usd": str(realized_today),
                             "limit_usd": str(self.limits.max_daily_loss_usd)},
                )
            risk_budget_remaining = self.limits.max_daily_loss_usd + min(realized_today, ZERO)
            if amount * self.limits.max_loss_per_trade_pct > risk_budget_remaining:
                raise RiskLimitError(
                    "ميزانية المخاطرة المتبقية لليوم لا تسمح بصفقة بهذا الحجم.",
                    code="trade_risk_budget",
                    details={
                        "required_risk_budget_usd": str(
                            quant_usd(amount * self.limits.max_loss_per_trade_pct)
                        ),
                        "remaining_risk_budget_usd": str(risk_budget_remaining),
                    },
                )

            self._assert_no_cooldown(connection, user_id, reference)

            fill_price = self._fill_price(snapshot, side="buy")
            fee = quant_usd(amount * bps_ratio(self.fee_bps) / (Decimal(1) + bps_ratio(self.fee_bps)))
            notional = quant_usd(amount - fee)
            quantity = quant_qty(notional / fill_price)
            if quantity <= ZERO:
                raise ValidationError("قيمة الصفقة صغيرة جداً بعد الرسوم لشراء أي كمية.")

            new_cash = quant_usd(cash - amount)
            connection.execute(
                "UPDATE accounts SET cash = ?, updated_at = ? WHERE user_id = ?",
                (str(new_cash), reference, user_id),
            )

            new_quantity = (dec(position["quantity"]) if position is not None else ZERO) + quantity
            new_cost_basis = existing_cost + amount
            self.db.upsert_position(
                connection,
                user_id,
                {
                    "token_key": snapshot.token_address_key,
                    "token_address": snapshot.token_address,
                    "symbol": snapshot.symbol,
                    "quantity": str(new_quantity),
                    "cost_basis": str(new_cost_basis),
                    "first_opened_at": int(position["first_opened_at"]) if position is not None else reference,
                    "updated_at": reference,
                },
            )

            order_id = self.db.insert_order(
                connection,
                {
                    "user_id": user_id,
                    "order_key": key,
                    "side": "buy",
                    "token_address": snapshot.token_address,
                    "token_key": snapshot.token_address_key,
                    "symbol": snapshot.symbol,
                    "quantity": str(quantity),
                    "price_usd": str(fill_price),
                    "reference_price_usd": str(snapshot.price_usd),
                    "notional_usd": str(notional),
                    "fee_usd": str(fee),
                    "cash_delta_usd": str(-amount),
                    "realized_pnl_usd": None,
                    "slippage_bps": self.slippage_bps,
                    "fee_bps": self.fee_bps,
                    "strategy_id": strategy_id,
                    "signal_id": signal_id,
                    "data_observed_at": snapshot.observed_at,
                    "created_at": reference,
                },
            )

            position_after = {
                "token_address": snapshot.token_address,
                "token_key": snapshot.token_address_key,
                "symbol": snapshot.symbol,
                "quantity": str(new_quantity),
                "cost_basis_usd": str(new_cost_basis),
                "average_cost_usd": (
                    str(quant_usd(new_cost_basis / new_quantity)) if new_quantity > ZERO else None
                ),
            }

        return {
            "mode": "paper",
            "order_id": order_id,
            "side": "buy",
            "token_address": snapshot.token_address,
            "symbol": snapshot.symbol,
            "quantity": str(quantity),
            "reference_price_usd": str(snapshot.price_usd),
            "fill_price_usd": str(fill_price),
            "notional_usd": str(notional),
            "fee_usd": str(fee),
            "cash_delta_usd": str(-amount),
            "cash_after_usd": str(new_cash),
            "slippage_bps": self.slippage_bps,
            "fee_bps": self.fee_bps,
            "data_observed_at": snapshot.observed_at,
            "position": position_after,
            "note": "محاكاة فقط — لم تُنشأ أو تُوقّع أو تُرسل أي معاملة TON.",
        }

    # --------------------------------------------------------------------- sell

    def sell(
        self,
        user_id: str,
        snapshot: PairSnapshot,
        *,
        token_quantity: Decimal | str | int | None = None,
        usd_amount: Decimal | str | int | None = None,
        order_key: str | None = None,
        strategy_id: str | None = None,
        signal_id: str | None = None,
        now: int | None = None,
    ) -> dict[str, Any]:
        reference = int(now if now is not None else self.clock())
        key = self._clean_order_key(order_key)
        if token_quantity is None and usd_amount is None:
            raise ValidationError("حدد الكمية (token_quantity) أو القيمة (usd_amount) للبيع.")
        self._assert_tradeable(snapshot, reference)

        self.ensure_account(user_id, reference)

        with self.db.transaction() as connection:
            if key:
                existing = self.db.find_order_by_key(connection, user_id, key)
                if existing is not None:
                    raise ConflictError(
                        "أمر مكرر: تم تنفيذ هذا الأمر التجريبي مسبقاً.",
                        details={"order_key": key, "order_id": existing["id"]},
                    )

            position = self.db.get_position(connection, user_id, snapshot.token_address_key)
            if position is None:
                raise RiskLimitError(
                    "لا توجد كمية تجريبية من هذه العملة للبيع.",
                    code="no_position",
                    details={"token_address": snapshot.token_address},
                )
            held = dec(position["quantity"])
            cost_basis = dec(position["cost_basis"])
            average_cost = cost_basis / held if held > ZERO else ZERO

            fill_price = self._fill_price(snapshot, side="sell")
            if token_quantity is not None:
                quantity = quant_qty(dec(token_quantity))
            else:
                requested_usd = quant_usd(dec(usd_amount))
                if requested_usd <= ZERO:
                    raise ValidationError("قيمة البيع يجب أن تكون أكبر من صفر.")
                quantity = quant_qty(requested_usd / fill_price)
            if quantity <= ZERO:
                raise ValidationError("كمية البيع يجب أن تكون أكبر من صفر.")
            if quantity > held:
                raise RiskLimitError(
                    "الكمية المطلوبة أكبر من الكمية المتاحة للبيع.",
                    code="insufficient_quantity",
                    details={"held": qty_str(held), "requested": qty_str(quantity)},
                )

            gross = quant_usd(quantity * fill_price)
            fee = quant_usd(gross * bps_ratio(self.fee_bps))
            net = quant_usd(gross - fee)
            cost_removed = quant_usd(average_cost * quantity)
            realized = quant_usd(net - cost_removed)

            account = connection.execute(
                "SELECT cash FROM accounts WHERE user_id = ?", (user_id,)
            ).fetchone()
            new_cash = quant_usd(dec(account["cash"]) + net)
            connection.execute(
                "UPDATE accounts SET cash = ?, updated_at = ? WHERE user_id = ?",
                (str(new_cash), reference, user_id),
            )

            remaining_quantity = quant_qty(held - quantity)
            remaining_cost = quant_usd(cost_basis - cost_removed)
            if remaining_quantity <= ZERO:
                self.db.delete_position(connection, user_id, snapshot.token_address_key)
                position_after = None
            else:
                self.db.upsert_position(
                    connection,
                    user_id,
                    {
                        "token_key": snapshot.token_address_key,
                        "token_address": snapshot.token_address,
                        "symbol": snapshot.symbol,
                        "quantity": str(remaining_quantity),
                        "cost_basis": str(remaining_cost),
                        "first_opened_at": int(position["first_opened_at"]),
                        "updated_at": reference,
                    },
                )
                position_after = {
                    "token_address": snapshot.token_address,
                    "token_key": snapshot.token_address_key,
                    "symbol": snapshot.symbol,
                    "quantity": str(remaining_quantity),
                    "cost_basis_usd": str(remaining_cost),
                    "average_cost_usd": str(quant_usd(remaining_cost / remaining_quantity)),
                }

            order_id = self.db.insert_order(
                connection,
                {
                    "user_id": user_id,
                    "order_key": key,
                    "side": "sell",
                    "token_address": snapshot.token_address,
                    "token_key": snapshot.token_address_key,
                    "symbol": snapshot.symbol,
                    "quantity": str(quantity),
                    "price_usd": str(fill_price),
                    "reference_price_usd": str(snapshot.price_usd),
                    "notional_usd": str(gross),
                    "fee_usd": str(fee),
                    "cash_delta_usd": str(net),
                    "realized_pnl_usd": str(realized),
                    "slippage_bps": self.slippage_bps,
                    "fee_bps": self.fee_bps,
                    "strategy_id": strategy_id,
                    "signal_id": signal_id,
                    "data_observed_at": snapshot.observed_at,
                    "created_at": reference,
                },
            )

        return {
            "mode": "paper",
            "order_id": order_id,
            "side": "sell",
            "token_address": snapshot.token_address,
            "symbol": snapshot.symbol,
            "quantity": str(quantity),
            "reference_price_usd": str(snapshot.price_usd),
            "fill_price_usd": str(fill_price),
            "notional_usd": str(gross),
            "fee_usd": str(fee),
            "cash_delta_usd": str(net),
            "cash_after_usd": str(new_cash),
            "realized_pnl_usd": str(realized),
            "average_cost_usd": str(quant_usd(average_cost)),
            "slippage_bps": self.slippage_bps,
            "fee_bps": self.fee_bps,
            "data_observed_at": snapshot.observed_at,
            "position": position_after,
            "position_closed": position_after is None,
            "note": "محاكاة فقط — لم تُنشأ أو تُوقّع أو تُرسل أي معاملة TON.",
        }

    # ----------------------------------------------------------------- portfolio

    def portfolio(
        self,
        user_id: str,
        *,
        marks: Mapping[str, Decimal | None] | None = None,
        now: int | None = None,
    ) -> dict[str, Any]:
        reference = int(now if now is not None else self.clock())
        account = self.ensure_account(user_id, reference)
        mark_map = marks or {}
        positions: list[dict[str, Any]] = []
        exposure = ZERO
        unrealized_total = ZERO
        for row in self.db.list_positions(user_id):
            quantity = dec(row["quantity"])
            cost_basis = dec(row["cost_basis"])
            mark = mark_map.get(row["token_key"])
            market_value = quant_usd(quantity * mark) if mark and mark > ZERO else None
            unrealized = quant_usd(market_value - cost_basis) if market_value is not None else None
            valuation = market_value if market_value is not None else cost_basis
            exposure += valuation
            if unrealized is not None:
                unrealized_total += unrealized
            positions.append(
                {
                    "token_address": row["token_address"],
                    "token_key": row["token_key"],
                    "symbol": row["symbol"],
                    "quantity": qty_str(quantity),
                    "cost_basis_usd": money_str(cost_basis),
                    "average_cost_usd": money_str(cost_basis / quantity if quantity > ZERO else None),
                    "mark_price_usd": money_str(mark) if mark else None,
                    "market_value_usd": money_str(market_value),
                    "unrealized_pnl_usd": money_str(unrealized),
                    "valuation": "market" if market_value is not None else "cost_basis",
                    "opened_at": row["first_opened_at"],
                    "updated_at": row["updated_at"],
                }
            )

        realized_total = dec(self.db.realized_pnl_total(user_id))
        equity = quant_usd(account.cash + exposure)
        with self.db.reader() as connection:
            realized_today = dec(
                self.db.realized_pnl_since(connection, user_id, utc_day_start(reference))
            )
        return {
            "mode": "paper",
            "user_scope": "authenticated_session",
            "cash_usd": money_str(account.cash),
            "start_balance_usd": money_str(account.start_balance),
            "equity_usd": money_str(equity),
            "exposure_usd": money_str(exposure),
            "exposure_pct": str(
                (exposure / equity).quantize(Decimal("0.0001")) if equity > ZERO else Decimal("0")
            ),
            "open_positions": len(positions),
            "positions": positions,
            "realized_pnl_total_usd": money_str(realized_total),
            "realized_pnl_today_usd": money_str(realized_today),
            "unrealized_pnl_usd": money_str(unrealized_total),
            "unrealized_complete": all(item["mark_price_usd"] for item in positions),
            "limits": self.limits.as_dict(),
            "as_of": reference,
        }

    # -------------------------------------------------------------------- orders

    def orders(self, user_id: str, limit: int = 50) -> list[dict[str, Any]]:
        return [self._order_json(row) for row in self.db.list_orders(user_id, limit)]

    @staticmethod
    def _order_json(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "mode": row["mode"],
            "side": row["side"],
            "token_address": row["token_address"],
            "token_key": row["token_key"],
            "symbol": row["symbol"],
            "quantity": qty_str(dec(row["quantity"])),
            "fill_price_usd": money_str(dec(row["price_usd"])),
            "reference_price_usd": money_str(dec(row["reference_price_usd"])),
            "notional_usd": money_str(dec(row["notional_usd"])),
            "fee_usd": money_str(dec(row["fee_usd"])),
            "cash_delta_usd": money_str(dec(row["cash_delta_usd"])),
            "realized_pnl_usd": (
                None if row["realized_pnl_usd"] is None else money_str(dec(row["realized_pnl_usd"]))
            ),
            "slippage_bps": row["slippage_bps"],
            "fee_bps": row["fee_bps"],
            "strategy_id": row["strategy_id"],
            "signal_id": row["signal_id"],
            "data_observed_at": row["data_observed_at"],
            "created_at": row["created_at"],
        }

    # ------------------------------------------------------------------ guards

    def _clean_order_key(self, order_key: str | None) -> str | None:
        if order_key is None:
            return None
        key = str(order_key).strip()
        if not key:
            return None
        if len(key) > MAX_ORDER_KEY_LENGTH:
            raise ValidationError(
                f"مفتاح الأمر أطول من {MAX_ORDER_KEY_LENGTH} حرفاً.",
                code="invalid_order_key",
            )
        if not all(char.isalnum() or char in "-_:." for char in key):
            raise ValidationError(
                "مفتاح الأمر يقبل الحروف والأرقام و - _ : . فقط.",
                code="invalid_order_key",
            )
        return key

    def _assert_amount(self, amount: Decimal) -> None:
        if amount <= ZERO:
            raise ValidationError("قيمة الصفقة يجب أن تكون أكبر من صفر.")
        if amount < MIN_TRADE_USD:
            raise ValidationError(f"أقل قيمة صفقة تجريبية {MIN_TRADE_USD}$.")
        if amount > MAX_TRADE_USD:
            raise ValidationError(f"أكبر قيمة صفقة تجريبية {MAX_TRADE_USD}$.")

    def _assert_tradeable(self, snapshot: PairSnapshot, now: int) -> None:
        if snapshot.chain != "ton":
            raise ValidationError("TON ZERO يتعامل مع أزواج TON فقط.")
        if snapshot.price_usd is None or snapshot.price_usd <= ZERO:
            raise ValidationError("لا يوجد سعر مرصود صالح لهذه العملة الآن.", code="price_unavailable")
        age = snapshot.data_age_seconds(now)
        if age > self.limits.max_price_age_seconds:
            raise ValidationError(
                "بيانات السعر قديمة؛ لا تنفيذ تجريبي على بيانات متأخرة.",
                code="stale_price_data",
                details={"age_seconds": age, "max_age_seconds": self.limits.max_price_age_seconds},
            )
        if snapshot.liquidity_usd is None or snapshot.liquidity_usd < self.limits.min_liquidity_usd:
            raise RiskLimitError(
                "سيولة المجمع أقل من الحد الأدنى المسموح للتداول التجريبي.",
                code="liquidity_below_minimum",
                details={
                    "liquidity_usd": money_str(snapshot.liquidity_usd),
                    "min_liquidity_usd": str(self.limits.min_liquidity_usd),
                },
            )

    def _assert_no_cooldown(self, connection: sqlite3.Connection, user_id: str, now: int) -> None:
        if self.limits.cooldown_after_losses <= 0:
            return
        rows = self.db.recent_closed_orders(
            connection, user_id, max(self.limits.cooldown_after_losses, 1)
        )
        losses = 0
        for row in rows:
            if dec(row["realized_pnl_usd"]) < ZERO:
                losses += 1
            else:
                break
        if losses < self.limits.cooldown_after_losses or not rows:
            return
        last_loss_at = int(rows[0]["created_at"])
        if now - last_loss_at < self.limits.cooldown_seconds:
            raise RiskLimitError(
                "فترة تهدئة بعد سلسلة خسائر تجريبية؛ لا صفقات شراء جديدة الآن.",
                code="cooldown_active",
                details={
                    "consecutive_losses": losses,
                    "cooldown_ends_at": last_loss_at + self.limits.cooldown_seconds,
                },
            )

    def _fill_price(self, snapshot: PairSnapshot, *, side: str) -> Decimal:
        price = snapshot.price_usd
        if price is None or price <= ZERO:
            raise ValidationError("لا يوجد سعر مرصود صالح لهذه العملة الآن.", code="price_unavailable")
        slip = bps_ratio(self.slippage_bps)
        fill = price * (Decimal(1) + slip) if side == "buy" else price * (Decimal(1) - slip)
        if fill <= ZERO:
            raise ValidationError("الانزلاق المكوّن يجعل السعر غير صالح.", code="invalid_fill_price")
        return quant_usd(fill)
