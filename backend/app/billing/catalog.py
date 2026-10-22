"""``config/plans.yaml``'ı okur: planlar ve ek dakika paketleri (ADR 0013)."""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, cast, get_args

import yaml

from app.providers.base import PaymentCurrency

Currency = PaymentCurrency
UsageKind = Literal["video", "voice"]

FREE_PLAN = "free"


class PlanCatalogError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Plan:
    key: str
    video_minutes: int
    voice_minutes: int
    # None = sınırsız
    chat_messages_per_day: int | None
    # Para birimi -> kuruş/sent. Boşsa plan satılmaz (ör. free).
    prices: dict[Currency, int]

    def allowance_s(self, kind: UsageKind) -> int:
        return (self.video_minutes if kind == "video" else self.voice_minutes) * 60


@dataclass(frozen=True, slots=True)
class Pack:
    key: str
    kind: UsageKind
    minutes: int
    valid_days: int
    prices: dict[Currency, int]


@dataclass(frozen=True, slots=True)
class PlanCatalog:
    plans: dict[str, Plan]
    packs: dict[str, Pack]

    def plan(self, key: str) -> Plan:
        # Config'den kaldırılmış bir plana bağlı eski abonelik ücretsiz plana düşer.
        return self.plans.get(key) or self.plans[FREE_PLAN]


def _int(value: Any, where: str, *, minimum: int = 0) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise PlanCatalogError(f"{where}: must be an integer >= {minimum}")
    return value


def _prices(value: Any, where: str) -> dict[Currency, int]:
    if not isinstance(value, dict):
        raise PlanCatalogError(f"{where}: must be a mapping of currency -> minor units")
    prices: dict[Currency, int] = {}
    for currency, amount in value.items():
        if currency not in get_args(Currency):
            raise PlanCatalogError(f"{where}: unsupported currency {currency!r}")
        prices[cast(Currency, currency)] = _int(amount, f"{where}.{currency}", minimum=1)
    return prices


def _section(data: dict[str, Any], name: str) -> dict[str, Any]:
    section = data.get(name) or {}
    if not isinstance(section, dict) or not all(isinstance(v, dict) for v in section.values()):
        raise PlanCatalogError(f"plans.yaml: {name} must be a mapping of mappings")
    return section


@lru_cache
def load_plan_catalog(path: Path) -> PlanCatalog:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise PlanCatalogError(f"{path}: must be a mapping")
    plans: dict[str, Plan] = {}
    for key, item in _section(data, "plans").items():
        where = f"plans.{key}"
        limit = item.get("chat_messages_per_day")
        plans[str(key)] = Plan(
            key=str(key),
            video_minutes=_int(item.get("video_minutes", 0), f"{where}.video_minutes"),
            voice_minutes=_int(item.get("voice_minutes", 0), f"{where}.voice_minutes"),
            chat_messages_per_day=(
                None if limit is None else _int(limit, f"{where}.chat_messages_per_day")
            ),
            prices=_prices(item.get("prices", {}), f"{where}.prices"),
        )
    if FREE_PLAN not in plans:
        raise PlanCatalogError("plans.yaml: a 'free' plan is required")
    if plans[FREE_PLAN].prices:
        raise PlanCatalogError("plans.yaml: the free plan cannot have prices")

    packs: dict[str, Pack] = {}
    for key, item in _section(data, "packs").items():
        where = f"packs.{key}"
        kind = item.get("kind")
        if kind not in get_args(UsageKind):
            raise PlanCatalogError(f"{where}.kind: must be one of {get_args(UsageKind)}")
        prices = _prices(item.get("prices", {}), f"{where}.prices")
        if not prices:
            raise PlanCatalogError(f"{where}.prices: a pack needs at least one price")
        packs[str(key)] = Pack(
            key=str(key),
            kind=cast(UsageKind, kind),
            minutes=_int(item.get("minutes"), f"{where}.minutes", minimum=1),
            valid_days=_int(item.get("valid_days"), f"{where}.valid_days", minimum=1),
            prices=prices,
        )
    return PlanCatalog(plans=plans, packs=packs)
