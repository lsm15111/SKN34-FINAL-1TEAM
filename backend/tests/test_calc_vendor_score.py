"""업체 고르기 기준 3가지와 골라 주기 순서(계산 엔진 vendor_score)."""

from dataclasses import dataclass, replace
from decimal import Decimal

from app.calc import vendor_score as vs


@dataclass(frozen=True)
class C:
    name: str
    estimate_total: int | None = 1_000_000
    vs_standard_pct: Decimal | None = Decimal(0)
    review_count: int = 0
    reply_hours: int | None = None
    visit_fee: int | None = 0
    state: str = "ok"
    shortlisted: bool = False


def oks(trade: str, c: C) -> list[bool]:
    return [x.ok for x in vs.checks(trade, c)]


def test_checklist_per_trade():
    assert vs.checklist("dobae").keys == ("estimate", "near", "many")
    assert vs.checklist("mokgong").keys == ("estimate", "near", "fast")
    assert vs.checklist("mokgong").why
    assert vs.checklist("floor").keys == ("estimate", "near", "free")
    assert vs.checklist("tile").keys == ("estimate", "near", "fast")
    assert vs.checklist("모름").keys == vs.checklist("dobae").keys
    assert vs.checklist("floor").labels == (
        "고른 일 가견적 있음",
        "표준견적서와 ±10% 안",
        "실측비 없음",
    )


def test_checks_thresholds():
    a = C("바른목공", vs_standard_pct=Decimal("-8.0"), review_count=33, reply_hours=1)
    assert oks("mokgong", a) == [True, True, True]
    # 가견적 없음 · 차이 모름 · 답 느림
    e = C(
        "준비목공", estimate_total=None, vs_standard_pct=None, reply_hours=18, state="no_estimate"
    )
    assert oks("mokgong", e) == [False, False, False]
    # ±10% 경계는 안, 넘으면 밖
    assert oks("dobae", C("가", vs_standard_pct=Decimal("10.0")))[1] is True
    assert oks("dobae", C("가", vs_standard_pct=Decimal("-10.5")))[1] is False
    # 리뷰 30개부터 · 실측비 0원이거나 비었으면 없음
    assert oks("dobae", C("가", review_count=30))[2] is True
    assert oks("dobae", C("가", review_count=29))[2] is False
    assert oks("floor", C("가", visit_fee=None))[2] is True
    assert oks("floor", C("가", visit_fee=30_000))[2] is False
    # 상태가 ok가 아니면 금액이 있어도 '가견적 있음'이 아니다
    assert oks("floor", C("가", state="blocked_retry"))[0] is False


def test_pick_order_checks_then_estimate():
    base = C("기준", review_count=0, visit_fee=0)
    cards = [
        replace(base, name="북가좌바닥", estimate_total=3_283_890, vs_standard_pct=Decimal(-12)),
        replace(base, name="홍제마루공방", estimate_total=3_863_629),
        replace(base, name="새결마루", estimate_total=3_553_605),
        replace(base, name="연희마루", estimate_total=3_100_000, vs_standard_pct=Decimal(15),
                visit_fee=50_000),
    ]  # fmt: skip
    got = vs.pick("floor", cards)
    assert [(p.card.name, p.met) for p in got] == [
        ("새결마루", 3), ("홍제마루공방", 3), ("북가좌바닥", 2),
    ]  # fmt: skip


def test_pick_skips_unpickable_and_respects_n():
    cards = [
        C("담은곳", shortlisted=True),
        C("견적없음", estimate_total=None, state="no_estimate"),
        C("멈춤", state="blocked_retry"),
        C("나", estimate_total=2_000_000),
        C("가", estimate_total=2_000_000),
    ]
    assert [p.card.name for p in vs.pick("dobae", cards)] == ["가", "나"]
    assert [p.card.name for p in vs.pick("dobae", cards, n=1)] == ["가"]
    assert vs.pick("dobae", cards, n=0) == []
    assert vs.pick("dobae", []) == []
