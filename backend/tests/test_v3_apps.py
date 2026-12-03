"""앱이 하는 일(업체 목록 · 골라 주기) 답. LLM 호출 없음."""

import asyncio
import re
import uuid
from datetime import date

import pytest
from v3_kb import repo_kb

from app.agent import llm
from app.agent.v3 import apps, context, orchestrator, templates, turn
from app.agent.v3.answer import Part
from app.agent.v3.schemas import (
    Button,
    GateResult,
    ProjectFacts,
    TurnContext,
    VendorCheckFact,
    VendorFact,
    VendorFacts,
)
from app.agent.v3.trades import BY_CODE
from app.config import settings

KB = repo_kb()
CTX = TurnContext(user_id=uuid.uuid4(), today=date(2026, 12, 3), mode="llm")
FLOOR = ProjectFacts(stage="standard", trades=["floor"])
BOTH = ProjectFacts(stage="standard", trades=["dobae", "floor"])
LABELS = ["고른 일 가견적 있음", "표준견적서와 ±10% 안", "실측비 없음"]


def v(name: str, total: int, *ok: bool, shortlisted: bool = False) -> VendorFact:
    checks = [
        VendorCheckFact(key=k, label=label, ok=o)
        for k, label, o in zip(("estimate", "near", "free"), LABELS, ok, strict=True)
    ]
    return VendorFact(
        vendor_id=uuid.uuid4(), name=name, rating="4.8", review_count=12,
        estimate_total=total, checks=checks, shortlisted=shortlisted,
    )  # fmt: skip


SAE = v("새결마루", 3_553_605, True, True, True)
HONG = v("홍제마루공방", 3_863_629, True, True, True)
BUK = v("북가좌바닥", 3_283_890, True, False, True)
MINE = v("담은마루", 3_400_000, True, True, False, shortlisted=True)


def vf(trade="floor", *, vendors=(SAE, HONG, BUK), picks=(SAE, HONG, BUK), left=3):
    return VendorFacts(
        trade=trade, vendors=list(vendors), picks=list(picks), labels=LABELS, left=left
    )


def loader(table: dict):
    asked: list[str] = []
    sorts: list[str] = []

    async def load(trade: str, sort: str = "estimate"):
        asked.append(trade)
        sorts.append(sort)
        return table.get(trade)

    load.asked = asked  # type: ignore[attr-defined]
    load.sorts = sorts  # type: ignore[attr-defined]
    return load


def lines(x) -> list[str]:
    return [s.text for sec in x.sections for s in sec.sentences]


def answer(kind, trades=(), facts=FLOOR, table=None):
    load = loader({"floor": vf()} if table is None else table)
    part = asyncio.run(apps.answer([apps.App(kind, tuple(trades))], facts, load))
    return part, load.asked


def test_pick_follows_the_calc_order_and_asks_before_shortlisting():
    part, asked = answer("pick_vendors")
    assert asked == ["floor"]  # 공정이 하나면 그 공정
    card = part.cards[0]
    assert (card.kind, card.trade) == ("vendor_pick", "floor")
    assert [x.name for x in card.vendors] == ["새결마루", "홍제마루공방", "북가좌바닥"]
    assert card.choices[-1].action == "vendors" and card.choices[-1].trade == "floor"
    ko = BY_CODE["floor"].ko
    said = lines(part)
    assert said[0] == templates.APP["pick"].format(ko=ko, labels=" · ".join(LABELS))
    assert said[-1] == templates.APP["pick_ask"].format(n=3)
    # 금액은 카드에만
    assert not re.search(r"\d{3},\d{3}|만\s*원", " ".join(said))


def test_pick_says_why_fewer_places_were_picked():
    part, _ = answer("pick_vendors", table={"floor": vf(picks=(SAE,), left=1)})
    assert templates.APP["pick_left"].format(left=1, n=1) in lines(part)
    assert [x.name for x in part.cards[0].vendors] == ["새결마루"]


def test_pick_when_full_none_or_all_taken():
    ko = BY_CODE["floor"].ko
    full, _ = answer("pick_vendors", table={"floor": vf(vendors=(MINE, SAE), picks=(), left=0)})
    assert lines(full) == [templates.APP["full"].format(ko=ko)]
    assert full.cards[0].kind == "vendors" and [x.name for x in full.cards[0].vendors] == [
        "담은마루"
    ]
    none, _ = answer("pick_vendors", table={"floor": vf(vendors=(), picks=())})
    assert lines(none) == [templates.APP["none"].format(ko=ko)]
    taken, _ = answer("pick_vendors", table={"floor": vf(vendors=(MINE,), picks=(), left=2)})
    assert lines(taken) == [templates.APP["no_pick"].format(ko=ko)]
    assert none.cards[0].kind == taken.cards[0].kind == "next_step"


def test_list_shows_three_places_in_the_given_order():
    many = (MINE, BUK, SAE, HONG)
    part, _ = answer("vendors", table={"floor": vf(vendors=many)})
    card = part.cards[0]
    assert card.kind == "vendors" and [x.name for x in card.vendors] == [
        "담은마루", "북가좌바닥", "새결마루",
    ]  # fmt: skip
    assert lines(part) == [templates.APP["list"].format(ko=BY_CODE["floor"].ko)]


def test_which_trade_is_asked_back_with_buttons_that_skip_the_gate():
    part, asked = answer("pick_vendors", facts=BOTH)
    assert asked == [] and lines(part) == [templates.APP["which_pick"]]
    got = [(c.trade, c.route, c.slot) for c in part.cards[0].choices]
    assert got == [("dobae", "guide", "app.pick_vendors"), ("floor", "guide", "app.pick_vendors")]


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("리뷰 많은 도배 업체 찾아줘", "reviews"),
        ("후기 순으로 보여 줘", "reviews"),
        ("별점 높은 곳", "rating"),
        ("평 좋은 업체 알려 줘", "rating"),
        ("일정 빠른 바닥 업체 추천해줘", "reply"),
        ("답이 빠른 곳", "reply"),
        ("빨리 해 주는 업체 있어요?", "reply"),
        ("제일 싼 업체", "estimate"),
        ("도배 업체 보여 줘", "estimate"),
    ],
)
def test_order_is_read_from_set_words(text, want):
    assert apps.sort_of(text) == want


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("강남구 도배 업체", "강남구"),
        ("노원 쪽 업체 보여 줘", "노원구"),
        ("성남시 근처 업체", "성남시"),
        ("고양이 키우는 집 업체", ""),  # '고양'만 있고 쪽 · 근처가 없으면 지역이 아니에요
        ("업체 보여 줘", ""),
    ],
)
def test_area_is_a_known_district_name(text, want):
    assert apps.area_of(text) == want


def test_button_value_keeps_only_set_orders_and_areas():
    value = apps.App("vendors", sort="reply", area="노원구").value()
    assert apps.from_button("vendors", "dobae", value) == apps.App(
        "vendors", ("dobae",), "reply", "노원구"
    )
    bad = apps.from_button("vendors", None, "drop table|어디든구")
    assert bad == apps.App("vendors", (), "estimate", "")
    assert apps.from_button("pick_vendors", "floor", None) == apps.App("pick_vendors", ("floor",))


def _near(name: str, sgg: str, reviews: int, reply: int | None = None) -> VendorFact:
    return v(name, 3_000_000, True, True, True).model_copy(
        update={"sgg": sgg, "review_count": reviews, "reply_hours": reply}
    )


NEAR = (_near("노원마루", "노원구", 30, 2), _near("도봉마루", "도봉구", 12, 20))


def test_list_in_the_asked_order_has_a_detail_button_per_vendor():
    table = {"floor": vf(vendors=NEAR).model_copy(update={"sort": "reviews", "area": "노원구"})}
    load = loader(table)
    part = asyncio.run(apps.answer([apps.App("vendors", sort="reviews")], FLOOR, load))
    assert load.sorts == ["reviews"]
    ko = BY_CODE["floor"].ko
    assert lines(part) == [templates.APP["list_by"].format(ko=ko, order="리뷰 많은 순")]
    card = part.cards[0]
    assert card.title == f"{ko} 업체 · 리뷰 많은 순"
    *details, every = card.choices
    assert [(c.action, c.trade, c.value) for c in details] == [
        ("vendor", "floor", str(x.vendor_id)) for x in NEAR
    ]
    assert [c.text for c in details] == [templates.APP_DETAIL.format(name=x.name) for x in NEAR]
    assert every.action == "vendors"


def test_list_keeps_only_the_asked_area_or_says_none_is_there():
    table = {"floor": vf(vendors=NEAR).model_copy(update={"area": "노원구"})}
    part = asyncio.run(apps.answer([apps.App("vendors", area="도봉구")], FLOOR, loader(table)))
    assert [x.name for x in part.cards[0].vendors] == ["도봉마루"]
    part = asyncio.run(apps.answer([apps.App("vendors", area="강남구")], FLOOR, loader(table)))
    assert lines(part)[0] == templates.APP["area_none"].format(area="강남구", here="노원구")
    assert [x.name for x in part.cards[0].vendors] == ["노원마루", "도봉마루"]


def test_reply_order_says_it_is_not_the_start_date():
    table = {"floor": vf(vendors=NEAR).model_copy(update={"sort": "reply"})}
    part = asyncio.run(apps.answer([apps.App("vendors", sort="reply")], FLOOR, loader(table)))
    assert lines(part)[-1] == templates.APP["reply_note"]


def test_pick_keeps_the_calc_order_whatever_order_was_asked():
    load = loader({"floor": vf()})
    asyncio.run(apps.answer([apps.App("pick_vendors", sort="reviews")], FLOOR, load))
    assert load.sorts == ["estimate"]


def test_which_trade_buttons_carry_the_order_and_area():
    app = apps.App("vendors", sort="reply", area="노원구")
    part = asyncio.run(apps.answer([app], BOTH, loader({})))
    assert {c.value for c in part.cards[0].choices} == {"reply|노원구"}


def test_trade_not_in_the_project_or_no_project_or_failed_read():
    part, asked = answer("vendors", ["tile"])
    assert asked == [] and lines(part) == [templates.APP["not_in"].format(ko=BY_CODE["tile"].ko)]
    part = asyncio.run(apps.answer([apps.App("vendors")], None, None))
    assert lines(part) == [templates.APP["no_project"]]
    assert part.cards[0].choices[0].action == "start"
    part, _ = answer("vendors", table={"floor": None})
    assert lines(part) == [templates.APP["failed"]]


@pytest.fixture
def no_llm(monkeypatch):
    async def down(*a, **k):
        raise llm.LLMError("시험: 호출 없음")

    for name in ("structured", "chat_tools", "embed_query"):
        monkeypatch.setattr(llm, name, down)
    monkeypatch.setattr(settings, "agent_context", True)


def _read_as(monkeypatch, got):
    async def read(text, history, **k):
        return got

    monkeypatch.setattr(context, "read", read)


def run(text, *, mode="llm", button=None, facts=FLOOR, load=None, waiting=None):
    ctx = CTX.model_copy(update={"mode": mode})
    return asyncio.run(
        turn.run_turn(
            text, ctx, kb=KB, facts=facts, button=button, waiting=waiting,
            load_vendors=load or loader({"floor": vf()}),
        )
    )  # fmt: skip


def test_app_words_are_answered_without_desks_or_rewriting(no_llm, monkeypatch):
    g = GateResult(route="guide", confidence=None, source="context")
    pick = (apps.App("pick_vendors"),)
    _read_as(monkeypatch, context.Read("업체 골라 줘", g, apps=pick, alone=True))
    wait = {"route": "trade", "trade": "floor", "slot": "floor.kind", "q": "바닥 비용"}
    r = run("업체 골라 줘", waiting=wait)
    a = r.answer
    assert [c.kind for c in a.cards] == ["vendor_pick"] and not a.failed
    assert a.trace.parts == ["app:pick_vendors"] and a.trace.prompts == []
    assert (r.source, r.confidence, r.waiting) == ("context", None, None)


def test_cannot_do_part_is_said_after_the_app_answer(no_llm, monkeypatch):
    g = GateResult(route="guide", confidence=None, source="context")
    got = context.Read(
        "업체 골라서 연락해 줘", g, apps=(apps.App("pick_vendors"),), cant=True, alone=True
    )
    _read_as(monkeypatch, got)
    said = lines(run("업체 골라서 연락해 줘").answer)
    assert said[-1] == templates.SOCIAL["do_for_me"]


@pytest.mark.parametrize("mode", ["llm", "free"])
def test_app_button_skips_the_gate_and_the_reading(no_llm, monkeypatch, mode):
    async def never(*a, **k):
        raise AssertionError("문맥 해석을 부르지 않아요")

    monkeypatch.setattr(context, "read", never)
    load = loader({"dobae": vf("dobae")})
    b = Button(route="guide", trade="dobae", slot="app.pick_vendors")
    r = run("도배 업체", mode=mode, button=b, facts=BOTH, load=load)
    assert load.asked == ["dobae"] and r.source == "button"
    assert r.answer.cards[0].kind == "vendor_pick" and r.answer.cards[0].trade == "dobae"


def test_app_part_comes_after_the_desk_answer(no_llm, monkeypatch):
    g = GateResult(route="trade", trades=["floor"], confidence=None, source="context")
    got = context.Read("강마루 장단점 알려 줘", g, apps=(apps.App("vendors", ("floor",)),))
    _read_as(monkeypatch, got)

    def desk(task, _kb):
        part = Part(route="trade", trade="floor")
        part.add(templates.section(["강마루는 바닥에 붙여요."], route="trade", trade="floor"), "")
        return part

    monkeypatch.setitem(orchestrator.AGENTS, "trade", desk)
    monkeypatch.setattr(turn, "registered", dict)
    a = run("마루 업체 보여 주고 강마루 장단점도 알려 줘").answer
    assert lines(a)[-1] == templates.APP["list"].format(ko=BY_CODE["floor"].ko)
    assert "강마루는 바닥에 붙여요." in [a.lead, *lines(a)]  # 결론 한 줄로 올라갈 수 있어요
    assert a.cards[-1].kind == "vendors" and a.trace.parts[-1] == "app:vendors"
