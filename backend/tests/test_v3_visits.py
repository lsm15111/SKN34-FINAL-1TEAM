"""채팅 실측 요청 확인 카드(agent.v3.visits): 고객 말 읽기 · 되묻기 칩 · 확인 카드. DB · LLM 호출 없음.
오늘은 2026-12-03(목)으로 고정한다."""

import asyncio
import uuid
from datetime import date

import pytest
from v3_kb import repo_kb

from app.agent.v3 import turn, visits
from app.agent.v3.answer import Part
from app.agent.v3.schemas import (
    Button,
    ProjectFacts,
    TurnContext,
    VisitFacts,
    VisitTradeFact,
    VisitVendorFact,
)
from app.agent.v3.templates import VISIT, VISIT_QUICK
from app.agent.v3.trades import BY_CODE
from app.calc.visit_day import When

TODAY = date(2026, 12, 3)
A, B, C = uuid.UUID(int=1), uuid.UUID(int=2), uuid.UUID(int=3)
X = uuid.UUID("abcdef01-2345-4678-9abc-def012345678")  # 대문자로 바꾸면 달라지는 id
FACTS = ProjectFacts(stage="visit", trades=["dobae"], rev=3, home=True)
FREE = {
    date(2026, 12, 5): ["am", "pm"],
    date(2026, 12, 7): ["am", "pm"],
    date(2026, 12, 12): ["am"],
    date(2026, 12, 25): ["am"],
}


def trade(code="dobae", vendors=None, chosen=False) -> VisitTradeFact:
    if vendors is None:
        vendors = [
            VisitVendorFact(vendor_id=A, name="결도배", state="ok", free=FREE),
            VisitVendorFact(
                vendor_id=B, name="한결인테리어", state="ok", free={date(2026, 12, 8): ["pm"]}
            ),
            VisitVendorFact(vendor_id=C, name="마루와벽", state="asked"),
        ]
    return VisitTradeFact(trade=code, vendors=vendors, chosen=chosen)


def facts(*trades: VisitTradeFact) -> VisitFacts:
    return VisitFacts(
        trades=list(trades or [trade()]),
        work_start=date(2027, 1, 14),
        holidays={date(2026, 12, 25): "성탄절"},
    )


def run(said, trades=(), f=FACTS, vf=None, loaded=True) -> Part:
    wish = said if isinstance(said, visits.Wish) else visits.wish_of(said)

    async def load():
        return (vf or facts()) if loaded else None

    part = Part(route="guide")
    asyncio.run(visits.answer(part, wish, trades, f, load, TODAY))
    return part


def lines(part: Part) -> list[str]:
    return [x.text for sec in part.sections for x in sec.sentences]


def chips(part: Part) -> list[str]:
    return [c.text for c in part.cards[-1].choices]


# ---- 고객 말 읽기 ----
@pytest.mark.parametrize(
    ("text", "when", "half"),
    [
        ("결도배에 다음 주 토요일 오전으로", When("weekday", weekdays=(5,), week=1), "am"),
        ("토요일 오후 2시쯤", When("weekday", weekdays=(5,)), "pm"),
        ("이번 주 토욜", When("weekday", weekdays=(5,), week=0), None),
        ("다다음 주 월, 수요일", When("weekday", weekdays=(2,), week=2), None),
        ("12월 9일 3시", When("date", month=12, day=9), "pm"),
        ("12/9 오전 10시", When("date", month=12, day=9), "am"),
        ("2027-01-05", When("date", year=2027, month=1, day=5), None),
        ("내일 아침", When("offset", days=1), "am"),
        ("모레", When("offset", days=2), None),
        ("10일 뒤", When("offset", days=10), None),
        ("2주 후 저녁", When("offset", days=14), "pm"),
        ("일주일 뒤", When("offset", days=7), None),
        ("이번 주말", When("weekend", week=0), None),
        ("주말 아무 때나", When("weekend", first=True), None),
        ("다음 주 평일", When("week", week=1, workdays=True), None),
        ("다음 주", When("week", week=1), None),
        ("10일", When("date", day=10), None),
        ("가장 빠른 날", When("any", first=True), None),
        ("평일 언제든", When("any", workdays=True, first=True), None),
        ("오전 오후 상관없이", When("any", first=True), None),
        ("32평 집", None, None),
        ("84.9㎡ 집", None, None),
        ("3일 동안", None, None),
    ],
)
def test_when_and_half_are_read_from_the_customer_words(text, when, half):
    w = visits.wish_of(text)
    assert (w.when, w.half) == (when, half)


@pytest.mark.parametrize(
    "text",
    [
        "결도배에 다음 주 토요일 오전으로 실측 요청해 줘",
        "도배 실측 잡아 줘",
        "실측 좀 와 달라고 해 주세요",
        "한결에 2주 뒤로 실측 부탁해요",
    ],
)
def test_clear_visit_requests_are_asked(text):
    assert visits.asked(text) is not None


@pytest.mark.parametrize(
    "text",
    [
        "실측 일정 요청 초안 만들어 줘",  # 초안 카드는 일정 담당
        "실측 요청은 어떻게 해요",
        "실측 요청하면 돈 들어요?",
        "언제 실측 요청할까요",
        "실측 요청 취소해 줘",
        "실측 날짜 바꿔 줘",
        "도배 업체 담아 줘",
        "실측이 뭐예요",
    ],
)
def test_questions_and_other_jobs_are_not_asked(text):
    assert visits.asked(text) is None


# ---- 칩 · 단추 값 ----
def test_chip_value_round_trips():
    w = visits.Wish(vendor=A, half="pm", when=When("weekday", weekdays=(5, 6), week=1, first=True))
    assert visits.from_value(visits.chip_value(w)) == w
    assert visits.from_value(visits.chip_value(visits.Wish())) == visits.Wish()


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        (None, visits.Wish()),
        ("a|b", visits.Wish()),
        ("x|y|z|w", visits.Wish()),
        (f"{str(X).upper()}|am|", visits.Wish(half="am")),
        (f"{A}|night|nope", visits.Wish(vendor=A)),
        (f"{A}||weekday:0:0:0:0:77:1:", visits.Wish(vendor=A)),
        ("|pm|date:0:0:12:9:::x", visits.Wish(half="pm")),
    ],
)
def test_forged_chip_parts_are_dropped(raw, want):
    assert visits.from_value(raw) == want


def test_send_value_round_trips_and_forged_values_are_refused():
    v = visits.value("dobae", A, date(2026, 12, 12), "am", 3)
    assert v == f"dobae:{A}:2026-12-12:am@3"
    assert visits.parse(v) == ("dobae", A, date(2026, 12, 12), "am", 3)
    for raw in (
        None,
        "",
        f"dobae:{A}:2026-12-12:am",
        f"dobae:{A}:2026-12-12:am@-1",
        f"dobae:{A}:2026-12-12:am@1234567890",
        f"kitchen:{A}:2026-12-12:am@1",
        f"dobae:{A}:2026-12-12:night@1",
        f"dobae:{A}:2026-12-1:am@1",
        f"dobae:{A}:2026-02-30:am@1",
        f"dobae:{str(X).upper()}:2026-12-12:am@1",
        f"dobae:{A}:2026-12-12:am:x@1",
        f"dobae:{A}:2026-12-12:am@1" + "0" * 300,
    ):
        assert visits.parse(raw) is None, raw


# ---- 답 ----
def test_full_request_makes_a_confirm_card_and_writes_nothing():
    part = run("결도배에 다음 주 토요일 오전으로 실측 요청해 줘")
    assert lines(part) == ["다음 주 토요일은 12.12(토)이에요.", VISIT["ask"]]
    card = part.cards[-1]
    assert (card.kind, card.title, card.text, card.trade) == (
        "visit_confirm",
        "실측 요청",
        VISIT["note"],
        "dobae",
    )
    assert [r.cells for r in card.table.rows] == [
        ["공정", "도배"],
        ["업체", "결도배"],
        ["날짜", "12.12(토) 오전"],
    ]
    cancel, send = card.choices
    assert (cancel.text, cancel.slot, cancel.value) == ("취소", visits.CANCEL, None)
    assert (send.text, send.slot) == ("실측 요청 보내기", visits.SEND)
    assert visits.parse(send.value) == ("dobae", A, date(2026, 12, 12), "am", 3)


def test_holiday_name_is_shown_on_the_card_for_a_named_day():
    card = run("결도배에 12월 25일 오전으로 실측 요청해 줘").cards[-1]
    assert card.table.rows[2].cells == ["날짜", "12.25(금) 오전 · 성탄절"]


def test_first_free_half_for_earliest_words():
    card = run("결도배에 가장 빠른 날로 실측 요청해 줘").cards[-1]
    assert card.kind == "visit_confirm" and card.table.rows[2].cells[1] == "12.5(토) 오전"


def test_no_vendor_named_asks_which_vendor_and_keeps_the_date():
    part = run("도배 다음 주 토요일 오전으로 실측 요청해 줘", ("dobae",))
    assert lines(part) == [VISIT["which_vendor"]]
    assert chips(part) == ["결도배", "한결인테리어"]  # 이미 요청한 업체는 빼요
    pick = part.cards[-1].choices[0]
    assert (pick.slot, pick.trade) == (visits.SLOT, "dobae")
    # 칩을 누르면 날짜 말을 다시 묻지 않고 확인 카드
    again = run(visits.from_value(pick.value), ("dobae",))
    assert again.cards[-1].kind == "visit_confirm"
    assert again.cards[-1].table.rows[2].cells == ["날짜", "12.12(토) 오전"]


def test_short_vendor_name_is_found_as_a_word():
    card = run("한결에 12월 8일 오후로 실측 요청해 줘").cards[-1]
    assert card.table.rows[1].cells == ["업체", "한결인테리어"]


def test_missing_date_offers_quick_chips():
    part = run("결도배에 실측 요청해 줘")
    assert lines(part) == [VISIT["when"]]
    assert (
        chips(part)
        == [
            f"{VISIT_QUICK['earliest']} 12.5(토) 오전",
            f"{VISIT_QUICK['recommend']} 12.12(토) 오전",  # 공사 시작 희망일 1.14 − 20일 = 12.25에 가까운 날
            f"{VISIT_QUICK['weekend']} 12.5(토) 오후",
            f"{VISIT_QUICK['next_week']} 12.7(월) 오전",
        ]
    )
    got = visits.from_value(part.cards[-1].choices[1].value)
    assert (got.vendor, got.half) == (A, "am")
    assert got.when == When("date", year=2026, month=12, day=12)


def test_one_day_without_half_asks_am_or_pm():
    part = run("결도배에 12월 7일로 실측 요청해 줘")
    assert lines(part) == ["12.7(월) 오전 · 오후 중 언제가 좋으세요?"]
    assert chips(part) == ["12.7(월) 오전", "12.7(월) 오후"]


def test_range_words_offer_the_free_halves_in_it():
    part = run("결도배에 다음 주에 실측 요청해 줘")
    assert lines(part) == [VISIT["pick"]]
    assert chips(part) == ["12.7(월) 오전", "12.7(월) 오후", "12.12(토) 오전"]


@pytest.mark.parametrize(
    ("text", "line"),
    [
        ("결도배에 12월 1일 오전으로 실측 요청해 줘", VISIT["past"]),
        ("결도배에 오늘 실측 요청해 줘", VISIT["today"]),
        ("결도배에 이번 주 화요일 실측 요청해 줘", VISIT["past"]),
        ("결도배에 2월 10일 실측 요청해 줘", "실측은 2027.2.4(목)까지 잡을 수 있어요."),
        ("결도배에 2월 30일 실측 요청해 줘", VISIT["unread"]),
    ],
)
def test_dates_that_cannot_be_used_say_why_and_offer_chips(text, line):
    part = run(text)
    assert lines(part) == [line]
    assert part.cards[-1].kind == "choices" and len(chips(part)) == 4


def test_closed_day_and_closed_half_offer_near_halves():
    part = run("결도배에 12월 9일 오전으로 실측 요청해 줘")
    assert lines(part) == ["결도배는 12.9(수)에 실측을 받을 수 없어요. 가까운 날을 골라 주세요."]
    assert chips(part) == ["12.5(토) 오전", "12.7(월) 오전", "12.7(월) 오후", "12.12(토) 오전"]
    part = run("결도배에 12월 12일 오후로 실측 요청해 줘")
    assert lines(part) == ["말씀하신 날 오후에는 안 돼요. 되는 때를 골라 주세요."]
    assert chips(part) == ["12.12(토) 오전"]


def test_vendor_states_and_trade_states_say_what_to_do():
    assert lines(run("마루와벽에 내일 실측 요청해 줘")) == ["마루와벽에는 이미 실측을 요청했어요."]
    stopped = trade(vendors=[VisitVendorFact(vendor_id=A, name="결도배", state="paused")])
    assert lines(run("결도배에 내일 실측 요청해 줘", vf=facts(stopped))) == [
        "결도배에는 지금 실측을 요청할 수 없어요."
    ]
    empty = trade(vendors=[VisitVendorFact(vendor_id=A, name="결도배", state="ok")])
    assert lines(run("결도배에 내일 실측 요청해 줘", vf=facts(empty))) == [
        "결도배는 지금 받을 수 있는 날이 없어요. 다른 업체를 담아 주세요."
    ]
    part = run("도배 실측 요청해 줘", ("dobae",), vf=facts(trade(vendors=[])))
    assert lines(part) == ["담은 도배 업체가 없어요. 업체를 담은 뒤에 실측을 요청할 수 있어요."]
    assert [(c.action, c.trade) for c in part.cards[-1].choices] == [("vendors", "dobae")]
    asked = trade(vendors=[VisitVendorFact(vendor_id=C, name="마루와벽", state="asked")])
    assert lines(run("도배 실측 요청해 줘", ("dobae",), vf=facts(asked))) == [
        "담은 도배 업체에는 모두 실측을 요청했어요."
    ]
    assert lines(run("도배 실측 요청해 줘", ("dobae",), vf=facts(trade(chosen=True)))) == [
        "도배 업체를 확정해서 더 요청할 수 없어요."
    ]
    tile = BY_CODE["tile"].ko
    assert lines(run("타일 실측 요청해 줘", ("tile",))) == [VISIT["not_in"].format(ko=tile)]


def test_two_trades_ask_which_trade_first():
    floor = trade("floor", [VisitVendorFact(vendor_id=B, name="바닥명가", state="ok", free=FREE)])
    part = run("실측 요청해 줘", vf=facts(trade(), floor))
    assert lines(part) == [VISIT["which_trade"]]
    assert chips(part) == [f"{BY_CODE['dobae'].ko} 실측", f"{BY_CODE['floor'].ko} 실측"]


def test_named_vendor_decides_the_trade_over_words_in_its_name():
    maru = trade(vendors=[VisitVendorFact(vendor_id=C, name="마루와벽", state="ok", free=FREE)])
    floor = trade("floor", [VisitVendorFact(vendor_id=B, name="바닥명가", state="ok", free=FREE)])
    card = run("마루와벽에 12월 5일 오전 실측 요청해 줘", ("floor",), vf=facts(maru, floor)).cards[
        -1
    ]
    assert card.kind == "visit_confirm" and card.table.rows[0].cells == ["공정", "도배"]


def test_no_project_or_unread_facts_do_not_make_a_card():
    part = run("결도배에 내일 실측 요청해 줘", f=None)
    assert lines(part) == [VISIT["no_project"]] and part.cards[-1].choices[0].action == "start"
    part = run("결도배에 내일 실측 요청해 줘", loaded=False)
    assert lines(part) == [VISIT["failed"]] and part.cards[-1].choices[0].action == "visits_new"


def test_result_card_tells_the_screen_to_lock():
    sent = visits.result(["결도배에 12.12(토) 오전 실측 요청을 보냈어요.", VISIT["later"]], "sent")
    assert lines(sent)[1] == VISIT["later"]
    card = sent.cards[-1]
    assert (card.kind, card.result, [c.action for c in card.choices]) == (
        "next_step",
        "sent",
        ["visits"],
    )
    for state, line in (("failed", VISIT["bad"]), ("cancelled", VISIT["cancelled"])):
        card = visits.result([line], state).cards[-1]
        assert (card.result, card.choices) == (state, [])


# ---- 턴: LLM 미사용 모드 규칙 · 칩 단추 ----
CTX = TurnContext(user_id=uuid.uuid4(), project_id=uuid.uuid4(), today=TODAY, mode="free")


def _turn(text, button=None, f=FACTS):
    async def load_visit():
        return facts()

    return asyncio.run(
        turn.run_turn(
            text, CTX, kb=repo_kb(), facts=f, button=button,
            load_visit=load_visit if f is not None else None,
        )
    )  # fmt: skip


def test_rule_answers_the_visit_card_without_the_gate():
    r = _turn("결도배에 다음 주 토요일 오전으로 실측 요청해 줘")
    assert r.answer.trace.parts == ["app:request_visit"] and r.answer.trace.prompts == []
    assert (r.answer.trace.source, r.answer.cards[-1].kind) == ("rule", "visit_confirm")


def test_chip_button_continues_without_the_gate():
    w = visits.Wish(vendor=A, when=When("date", year=2026, month=12, day=7))
    b = Button(route="guide", trade="dobae", slot=visits.SLOT, value=visits.chip_value(w))
    r = _turn("12.7(월)", button=b)
    assert r.answer.trace.source == "button"
    assert [c.text for c in r.answer.cards[-1].choices] == ["12.7(월) 오전", "12.7(월) 오후"]
    pm = r.answer.cards[-1].choices[1]
    b = Button(route="guide", trade="dobae", slot=pm.slot, value=pm.value)
    card = _turn(pm.text, button=b).answer.cards[-1]
    assert card.kind == "visit_confirm" and card.table.rows[2].cells == ["날짜", "12.7(월) 오후"]


def test_without_a_project_the_rule_says_to_make_one():
    r = _turn("결도배에 내일 실측 요청해 줘", f=None)
    assert [x.text for s in r.answer.sections for x in s.sentences] == [VISIT["no_project"]]
