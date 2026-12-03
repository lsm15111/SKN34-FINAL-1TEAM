"""업체 고르기 기준(공정마다 3가지)과 골라 주기 순서. 업체 칸과 상담이 같은 값을 쓴다.

DB · HTTP · 시계를 모른다. 가견적 · 표준견적서 대비 % · 리뷰 수 · 답 시간 · 실측비 · 카드 상태는
업체 목록이 이미 센 값을 그대로 받는다.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol

CheckKey = Literal["estimate", "near", "fast", "many", "free"]

NEAR_PCT = 10  # 표준견적서와 차이가 이 % 안이면(경계 포함) 비슷함
FAST_HOURS = 1  # 실측 요청에 답하기까지 걸린 시간(가운데 값)
MANY_REVIEWS = 30
PICK = 3  # 골라 주는 수(공정마다 담기 칸 수)

LABEL: dict[CheckKey, str] = {
    "estimate": "고른 일 가견적 있음",
    "near": f"표준견적서와 ±{NEAR_PCT}% 안",
    "fast": f"답 {FAST_HOURS}시간 안",
    "many": f"리뷰 {MANY_REVIEWS}개 넘게",
    "free": "실측비 없음",
}
# 공정마다 볼 3가지와 까닭(없으면 None). 모르는 공정은 도배 기준
BY_TRADE: dict[str, tuple[tuple[CheckKey, ...], str | None]] = {
    "dobae": (("estimate", "near", "many"), None),
    "mokgong": (
        ("estimate", "near", "fast"),
        "목공은 도배보다 먼저 끝나야 해서 날짜를 빨리 맞출 곳이 좋아요",
    ),
    "floor": (("estimate", "near", "free"), None),
    "tile": (("estimate", "near", "fast"), None),
}


class Card(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def estimate_total(self) -> int | None: ...
    @property
    def vs_standard_pct(self) -> Decimal | None: ...
    @property
    def review_count(self) -> int: ...
    @property
    def reply_hours(self) -> int | None: ...
    @property
    def visit_fee(self) -> int | None: ...
    @property
    def state(self) -> str: ...
    @property
    def shortlisted(self) -> bool: ...


@dataclass(frozen=True)
class Check:
    key: CheckKey
    label: str
    ok: bool


@dataclass(frozen=True)
class Checklist:
    keys: tuple[CheckKey, ...]
    why: str | None

    @property
    def labels(self) -> tuple[str, ...]:
        return tuple(LABEL[k] for k in self.keys)


def checklist(trade: str) -> Checklist:
    keys, why = BY_TRADE.get(trade, BY_TRADE["dobae"])
    return Checklist(keys, why)


def _ok(key: CheckKey, c: Card) -> bool:
    if key == "estimate":
        return c.state == "ok" and c.estimate_total is not None
    if key == "near":
        return c.vs_standard_pct is not None and abs(Decimal(c.vs_standard_pct)) <= NEAR_PCT
    if key == "fast":
        return c.reply_hours is not None and c.reply_hours <= FAST_HOURS
    if key == "many":
        return c.review_count >= MANY_REVIEWS
    return not c.visit_fee  # 실측비 0원이거나 비었음


def checks(trade: str, c: Card) -> tuple[Check, ...]:
    """그 공정 3가지를 업체가 맞추는지(순서는 checklist 그대로)."""
    return tuple(Check(k, LABEL[k], _ok(k, c)) for k in checklist(trade).keys)


@dataclass(frozen=True)
class Pick:
    card: Card
    checks: tuple[Check, ...]

    @property
    def met(self) -> int:
        return sum(x.ok for x in self.checks)


def pick(trade: str, cards: Iterable[Card], n: int = PICK) -> list[Pick]:
    """담을 수 있는 업체(가견적 있음 · 아직 안 담음) 가운데 n곳.

    기준을 많이 맞춘 순 → 가견적 낮은 순 → 상호 순.
    """
    can = [
        Pick(c, checks(trade, c))
        for c in cards
        if c.state == "ok" and c.estimate_total is not None and not c.shortlisted
    ]
    can.sort(key=lambda p: (-p.met, p.card.estimate_total or 0, p.card.name))
    return can[: max(n, 0)]
