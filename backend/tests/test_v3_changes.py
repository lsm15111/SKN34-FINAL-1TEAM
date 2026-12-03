"""채팅으로 내 공사 바꾸기: 고객 말 읽기 · 확인 카드 · 단추 값 · 정해 둔 글. LLM 호출 없음."""

import asyncio
import uuid
from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError
from v3_kb import repo_kb

from app.agent.v3 import changes, turn
from app.agent.v3.answer import Part
from app.agent.v3.changes import Step
from app.agent.v3.schemas import ProjectFacts, TurnContext
from app.agent.v3.templates import CHANGE
from app.project.schemas import HomeChange

KB = repo_kb()
CTX = TurnContext(
    user_id=uuid.uuid4(), project_id=uuid.uuid4(), today=date(2026, 12, 3), mode="free"
)
DOBAE = ProjectFacts(
    stage="standard", trades=["dobae"], area_m2=69.4, area_basis="supply", grade="basic",
    rev=3, home=True,
)  # fmt: skip
FLOOR = DOBAE.model_copy(update={"trades": ["floor"], "grade": None, "floor_kind": "maru"})
BOTH = DOBAE.model_copy(update={"trades": ["dobae", "floor"], "floor_kind": "maru"})


def card_of(text: str, f: ProjectFacts | None = DOBAE, trades: tuple[str, ...] = ()):
    part = Part(route="guide")
    changes.answer(part, changes.wish_of(text), trades, f)
    said = [x.text for s in part.sections for x in s.sentences]
    return said, (part.cards[0] if part.cards else None)


@pytest.mark.parametrize(
    ("text", "m2", "pyeong", "basis"),
    [
        ("내 공사 평수 32평으로 바꿔 줘", "105.8", "32", ""),
        ("34평에서 32평으로 바꿔 줘", "105.8", "32", ""),
        ("평수를 25.5로 바꿔 줘", "84.3", "25.5", ""),
        ("전용 84㎡로 바꿔 줘", "84", None, "exclusive"),
        ("공급 면적 110m2로 고쳐 줘", "110", None, "supply"),
        ("평당 3만 원이면 바꿔 줘", None, None, ""),
    ],
)
def test_area_is_read_from_the_words_and_pyeong_goes_through_the_calc_engine(
    text, m2, pyeong, basis
):
    w = changes.wish_of(text)
    assert w.m2 == (Decimal(m2) if m2 else None)
    assert w.pyeong == (Decimal(pyeong) if pyeong else None)
    assert w.basis == basis


@pytest.mark.parametrize(
    ("text", "named", "drops", "extra"),
    [
        (
            "마루 빼고 목공 몰딩 추가해 줘",
            ("floor", "mokgong"),
            ("floor",),
            {"mokgong": ("molding",)},
        ),
        ("도배 공정 추가해 줘", ("dobae",), (), {}),
        ("빼 줘, 마루", ("floor",), ("floor",), {}),
        ("강마루를 데코타일로 바꿔 줘", ("floor",), (), {"floor": "deco"}),
        ("합지에서 실크로 바꿔 줘", ("dobae",), (), {"grade": "basic"}),
        ("몰딩이랑 걸레받이 추가해 줘", ("mokgong",), (), {"mokgong": ("molding", "base")}),
    ],
)
def test_trades_to_add_or_drop_are_read_from_the_words(text, named, drops, extra):
    w = changes.wish_of(text)
    assert (w.named, w.drops) == (named, drops)
    for k, v in extra.items():
        assert getattr(w, k) == v


@pytest.mark.parametrize(
    "text",
    ["도배 공정 추가해 줘", "내 공사 평수 32평으로 바꿔 줘", "바닥 공정 빼 줘", "마루도 넣어 줘",
     "벽지 실크로 바꿔 줘", "전용 84㎡로 바꿔 줘"],
)  # fmt: skip
def test_clear_change_words_are_taken_without_the_context_reading(text):
    assert changes.asked(text) is not None


@pytest.mark.parametrize(
    "text",
    ["도배 추가하면 얼마예요?", "도배 빼고 목공만 설명해 줘", "실크로 바꾸는 게 나을까", "욕실 추가해 줘",
     "벽지 곰팡이가 생겼어요", "평당 얼마로 바꿔?"],
)  # fmt: skip
def test_questions_and_other_trades_are_not_taken_as_change_words(text):
    assert changes.asked(text) is None


def test_area_card_shows_before_and_after_and_needs_a_press():
    said, card = card_of("내 공사 평수 32평으로 바꿔 줘")
    assert said == [CHANGE["ask"], CHANGE["after"]]
    assert (card.kind, card.title, card.table.cols) == (
        "confirm",
        "내 공사 바꾸기",
        ["", "지금", "바꾸면"],
    )
    assert [r.cells for r in card.table.rows] == [["면적", "69.4㎡ · 공급", "105.8㎡ · 공급(32평)"]]
    apply, cancel = card.choices
    assert (apply.text, apply.slot, apply.value) == (
        "적용하기",
        changes.APPLY,
        "area:105.8:supply@3",
    )
    assert (cancel.text, cancel.slot, cancel.value) == ("취소", changes.CANCEL, None)


def test_adding_wallpaper_without_a_grade_offers_one_button_per_wallpaper():
    said, card = card_of("도배 공정 추가해 줘", FLOOR)
    assert said == [CHANGE["ask_pick"].format(name="벽지"), CHANGE["after"]]
    assert [r.cells for r in card.table.rows] == [
        ["공정", "바닥", "바닥 · 도배"],
        ["벽지", "—", "실크 · 합지 중 고르기"],
    ]
    assert [(c.text, c.value) for c in card.choices] == [
        ("실크로 적용하기", "add:dobae:basic@3"),
        ("합지로 적용하기", "add:dobae:economy@3"),
        ("취소", None),
    ]


def test_drop_and_add_together_and_only_named_trades_change():
    _, card = card_of("마루 빼고 목공 몰딩 추가해 줘", BOTH, ("floor", "mokgong", "dobae"))
    assert [r.cells for r in card.table.rows] == [
        ["공정", "도배 · 바닥", "도배 · 목공"],
        ["목공 할 곳", "—", "몰딩"],
    ]
    assert card.choices[0].value == "drop:floor;add:mokgong:molding@3"
    # 문맥 해석이 고른 공종이라도 고객 말에 없으면 바꾸지 않아요
    _, card = card_of("강마루를 데코타일로 바꿔 줘", BOTH, ("floor", "dobae"))
    assert card.choices[0].value == "add:floor:deco@3"


@pytest.mark.parametrize(
    ("text", "facts", "line"),
    [
        ("도배 빼 줘", DOBAE, CHANGE["last"].format(ko="도배")),
        ("현관 타일 추가해 줘", DOBAE, CHANGE["tile"]),
        ("69.4㎡로 바꿔 줘", DOBAE, CHANGE["same_area"]),
        ("500㎡로 바꿔 줘", DOBAE, CHANGE["area_range"]),
        ("도배 공정 추가해 줘", DOBAE, CHANGE["has"].format(ko="도배")),
        ("벽지 실크로 바꿔 줘", DOBAE, CHANGE["same"].format(ko="도배")),
        ("바닥 공정 빼 줘", DOBAE, CHANGE["not_in"].format(ko="바닥")),
        ("목공 추가해 줘", DOBAE, CHANGE["mok_items"]),
        ("욕실 추가해 줘", DOBAE, CHANGE["other"].format(ko="욕실")),
        ("32평으로 바꿔 줘", DOBAE.model_copy(update={"locked": True}), CHANGE["locked"]),
        ("32평으로 바꿔 줘", DOBAE.model_copy(update={"home": False}), CHANGE["old"]),
        ("32평으로 바꿔 줘", None, CHANGE["no_project"]),
        ("바꿔 줘", DOBAE, CHANGE["what"]),
    ],
)
def test_what_cannot_change_says_why_without_a_card(text, facts, line):
    said, card = card_of(text, facts, ("bath",) if "욕실" in text else ())
    assert said == [line] and card is None


def test_known_lines_stay_beside_a_card_that_changes_the_rest():
    said, card = card_of("32평으로 바꾸고 현관 타일도 추가해 줘")
    assert said == [CHANGE["ask"], CHANGE["tile"], CHANGE["after"]]
    assert card.choices[0].value == "area:105.8:supply@3"


STEPS = [
    Step("area", m2=Decimal("105.8"), basis="exclusive"),
    Step("drop", "floor"),
    Step("add", "mokgong", "molding+door"),
    Step("add", "dobae", "economy"),
]


def test_button_value_round_trips_into_the_project_change_body():
    raw = changes.value(STEPS, 7)
    assert raw == "area:105.8:exclusive;drop:floor;add:mokgong:molding+door;add:dobae:economy@7"
    assert changes.parse(raw) == (STEPS, 7)
    body = HomeChange.model_validate(changes.fields(STEPS))
    assert (body.area_m2, body.area_basis, body.drop) == (Decimal("105.8"), "exclusive", ["floor"])
    assert (body.add_mokgong, body.add_dobae, body.add_floor) == (
        ["molding", "door"],
        "economy",
        None,
    )
    with pytest.raises(ValidationError):  # 정해 둔 칸만
        HomeChange.model_validate({"title": "다른 이름"})


@pytest.mark.parametrize(
    "raw",
    ["area:999:supply@1", "area:84:north@1", "area:84.25:supply@1", "drop:tile@1", "drop:bath@1",
     "add:dobae:gold@1", "add:mokgong:molding+molding@1", "add:mokgong:@1", "drop:floor;drop:floor@1",
     "area:84:supply", "drop:floor@x", "drop:floor;drop:dobae;drop:mokgong;area:84:supply;add:floor:maru@1",
     "@1", "", None, "drop:floor@1" + "x" * 300],
)  # fmt: skip
def test_forged_button_values_are_refused(raw):
    assert changes.parse(raw) is None


def test_lines_after_applying_list_only_what_changed():
    assert changes.done_lines(STEPS) == [
        CHANGE["applied"], "면적: 105.8㎡ · 전용", "뺀 공정: 바닥", "더한 목공 할 곳: 몰딩 · 방문",
        "도배 벽지: 합지",
    ]  # fmt: skip
    part = changes.result(changes.done_lines(STEPS[:1]), done=True)
    assert [c.action for c in part.cards[0].choices] == ["standard", "plan"]
    assert not changes.result([CHANGE["cancelled"]]).cards


def test_fixed_turn_keeps_the_memo_and_clears_the_asked_slot():
    r = turn.fixed_turn(changes.result([CHANGE["cancelled"]]), CTX, [changes.CANCEL], ("식구: 넷",))
    assert [x.text for s in r.answer.sections for x in s.sentences] == [CHANGE["cancelled"]]
    assert (r.source, r.waiting, r.brief, r.answer.failed) == ("button", None, ("식구: 넷",), False)
    assert r.answer.trace.parts == [changes.CANCEL]


def run(text: str, facts: ProjectFacts | None = DOBAE, mode: str = "free"):
    ctx = CTX.model_copy(update={"mode": mode})
    return asyncio.run(turn.run_turn(text, ctx, kb=KB, facts=facts))


def test_change_words_get_the_card_without_the_context_reading():
    r = run("내 공사 평수 32평으로 바꿔 줘")
    assert r.answer.trace.route == "guide" and r.answer.trace.parts == ["app:change_project"]
    assert [c.kind for c in r.answer.cards] == ["confirm"]
    assert not any(c.kind == "confirm" for c in run("도배 추가하면 얼마예요?").answer.cards)


def test_change_words_are_not_refused_as_something_ai_cannot_do():
    r = run("도배 공정 추가해 줘", FLOOR)
    said = " ".join(x.text for s in r.answer.sections for x in s.sentences)
    assert "대신 못 해요" not in said and r.answer.cards[0].kind == "confirm"


THREE = BOTH.model_copy(
    update={"trades": ["dobae", "mokgong", "floor"], "area_m2": 84.9, "mokgong_items": ["molding"], "rev": 1}
)  # fmt: skip


@pytest.mark.parametrize(
    ("text", "lines", "value"),
    [
        ("내 공사 이름 '상계동 32평'으로 바꿔 줘", [CHANGE["name"]], None),
        ("방이 세 개인데 방 하나는 빼고 거실만 도배하는 걸로 해 줘", [CHANGE["part"]], None),
        ("천장은 빼고 벽만 도배하는 걸로 수정해 줘", [CHANGE["part"]], None),
        ("잠깐, 그거 취소할래. 역시 24평 그대로 둬", [CHANGE["keep"], "면적: 84.9㎡ · 공급"], None),
        ("우리 집 평수 24평 말고 32평으로 수정해 줘", [CHANGE["ask"], CHANGE["after"]], "area:105.8:supply@1"),
        ("대신 도배 공정만 하나 추가해 줘", [CHANGE["has"].format(ko="도배")], None),
    ],
)  # fmt: skip
def test_names_spaces_and_keep_words_do_not_open_a_wrong_card(text, lines, value):
    r = run(text, THREE)
    assert [x.text for s in r.answer.sections for x in s.sentences] == lines
    assert [c.choices[0].value for c in r.answer.cards if c.kind == "confirm"] == (
        [value] if value else []
    )


def test_keep_words_with_a_change_left_still_change():
    assert not changes.wish_of("도배는 그대로 두고 바닥만 빼 줘").keep
    assert changes.wish_of("마루 빼지 말고 그대로 둬").keep
    assert changes.wish_of("빼 줘, 마루").drops == ("floor",)


def test_danger_words_get_the_safety_text_before_a_change_card():
    r = run("두꺼비집에서 타는 냄새가 나는데 바닥 빼 줘", BOTH)
    assert r.answer.trace.parts == ["safety"] and not r.answer.cards
