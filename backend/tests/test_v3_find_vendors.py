"""공종 담당의 업체 찾기 도구(find_vendors)와 판단 루프 연결. LLM 호출 없음."""

import asyncio
import inspect
import json
import uuid
from dataclasses import replace
from datetime import date

import pytest
from v3_kb import repo_kb

from app.agent import llm
from app.agent.v3 import agent_desk, agent_loop, agent_verify, apps, templates, trade_agent
from app.agent.v3.answer import Part, Task
from app.agent.v3.schemas import ProjectFacts, TurnContext, UiCard, VendorFact, VendorFacts
from app.agent.v3.specialists.floor import agent as floor_agent
from app.agent.v3.specialists.floor import desk

KB = repo_kb()
CTX = TurnContext(
    user_id=uuid.uuid4(), project_id=uuid.uuid4(), today=date(2026, 12, 3), mode="llm"
)
FLOOR = ProjectFacts(stage="standard", trades=["floor"])


def vendor(name: str, sgg: str, reviews: int, reply: int | None = 3) -> VendorFact:
    return VendorFact(
        vendor_id=uuid.uuid4(), name=name, rating="4.7", review_count=reviews,
        estimate_total=3_456_789, sgg=sgg, done_count=4, reply_hours=reply,
    )  # fmt: skip


ROWS = [
    vendor("노원마루", "노원구", 30),
    vendor("도봉마루", "도봉구", 12),
    vendor("중랑마루", "중랑구", 8),
    vendor("성북마루", "성북구", 2),
]


def task(facts: ProjectFacts | None = FLOOR, text: str = "리뷰 많은 마루 업체 보여 줘") -> Task:
    return Task(text=text, route="trade", trades=["floor"], policy=[], ctx=CTX, facts=facts)


@pytest.fixture
def lookup():
    """턴이 담당을 부르는 동안 걸어 두는 업체 읽기(apps.LOOKUP)를 시험에서 건다."""
    seen: list[tuple[str, str]] = []
    box = {"got": VendorFacts(trade="floor", vendors=ROWS, area="노원구")}

    async def load(trade, sort):
        seen.append((trade, sort))
        got = box["got"]
        return got.model_copy(update={"sort": sort}) if got else None

    load.seen, load.box = seen, box  # type: ignore[attr-defined]
    token = apps.LOOKUP.set(load)
    yield load
    apps.LOOKUP.reset(token)


def find(args, t: Task | None = None) -> tuple[dict, agent_desk.Out, agent_desk.State]:
    st = agent_desk.State(desk.FLOOR)
    out = agent_desk.call("find_vendors", args, t or task(), KB, st)
    if inspect.isawaitable(out):  # 칸이 틀리면 읽지 않고 바로 오류 글
        out = asyncio.run(out)
    return json.loads(out.content), out, st


def test_tool_reads_the_asked_order_and_keeps_amounts_on_the_card(lookup):
    body, out, st = find({"sort": "reviews"})
    assert out.ok and lookup.seen == [("floor", "reviews")]
    assert body["order"] == "리뷰 많은 순" and body["area"] == "노원구"
    assert [x["name"] for x in body["data"]] == ["노원마루", "도봉마루", "중랑마루"]
    assert body["data"][0] == {
        "ref": "vendor:1", "name": "노원마루", "sgg": "노원구", "rating": "4.7", "reviews": 30,
        "done": 4, "reply_hours": 3, "estimate": "가견적 있음", "shortlisted": False,
    }  # fmt: skip
    assert (
        "3456789" not in out.content and "3,456,789" not in out.content
    )  # 금액은 LLM에 주지 않아요
    [card] = st.ui
    assert (card.kind, card.trade, card.title) == ("vendors", "floor", "바닥 업체 · 리뷰 많은 순")
    assert [c.value for c in card.choices if c.action == "vendor"] == [
        str(x.vendor_id) for x in ROWS[:3]
    ]
    assert card.vendors[0].estimate_total == 3_456_789


def test_tool_keeps_the_asked_area_or_says_none_is_there(lookup):
    body, _, st = find({"sort": "estimate", "area": "도봉구"})
    assert [x["name"] for x in body["data"]] == ["도봉마루"] and "area_note" not in body
    assert st.ui[0].title == "바닥 업체"
    body, _, _ = find({"sort": "estimate", "area": "강남구 쪽"})
    assert body["area_note"] == "강남구에는 업체가 없어서 이 집이 있는 곳 업체예요"
    assert len(body["data"]) == apps.SHOW


def test_reply_order_says_it_is_not_the_start_date(lookup):
    body, _, _ = find({"sort": "reply"})
    assert (
        body["order"] == "답이 빠른 순"
        and "공사를 빨리 시작하는 차례가 아니에요" in body["sort_note"]
    )


def test_vendor_names_are_masked_and_cut(lookup):
    long = "010-1234-5678로 바로 전화 주세요 " + "가나다라마바사" * 5
    lookup.box["got"] = VendorFacts(trade="floor", vendors=[vendor(long, "노원구", 1)])
    body, _, _ = find({"sort": "reviews"})
    name = body["data"][0]["name"]
    assert "1234" not in name and len(name) <= agent_desk.NAME_MAX


def test_no_project_other_trade_failed_read_or_no_lookup(lookup):
    body, out, st = find({"sort": "reviews"}, task(None))
    assert out.ok and body["vendors"] is None and not st.ui
    body, _, _ = find({"sort": "reviews"}, task(ProjectFacts(stage="standard", trades=["dobae"])))
    assert body["note"] == "이 공사에는 바닥 공정이 없어요"
    lookup.box["got"] = None
    body, out, st = find({"sort": "reviews"})
    assert not out.ok and body["error"] == "업체 목록을 읽지 못했어요" and not st.ui
    lookup.box["got"] = VendorFacts(trade="floor", vendors=[])
    body, _, st = find({"sort": "reviews"})
    assert body["data"] == [] and body["note"] == "가견적을 낸 업체가 아직 없어요" and not st.ui
    assert lookup.seen == [("floor", "reviews")] * 2  # 공사 정보 · 공정이 없으면 읽지 않아요
    token = apps.LOOKUP.set(None)
    try:
        body, _, _ = find({"sort": "reviews"})
    finally:
        apps.LOOKUP.reset(token)
    assert body["vendors"] is None


def test_only_set_orders_and_fields(lookup):
    body, out, _ = find({"sort": "cheapest"})
    assert not out.ok and body["error"] == "정해 둔 차례가 아니에요"
    body, out, _ = find({"sort": "reviews", "project_id": str(uuid.uuid4())})
    assert not out.ok and body["error"] == "정해 둔 칸만 넣어요"
    tile = agent_desk.State(replace(desk.FLOOR, tools=("handoff",)))
    out = agent_desk.call("find_vendors", {"sort": "reviews"}, task(), KB, tile)
    assert json.loads(out.content)["error"] == "없는 도구예요"
    assert lookup.seen == []


def test_tool_is_offered_with_the_set_orders():
    d = next(x for x in agent_desk.defs(desk.FLOOR) if x["name"] == "find_vendors")
    assert d["parameters"]["properties"]["sort"]["enum"] == list(apps.SORTS)
    assert d["parameters"]["required"] == ["sort"]


def _reply(text="", calls=None):
    return {"text": text, "tool_calls": calls or [], "stop": "stop",
            "usage": {"input": 10, "cached": 0, "output": 5}}  # fmt: skip


def test_loop_waits_for_the_tool_and_puts_the_card_under_the_answer(lookup, monkeypatch):
    said = "리뷰 많은 순으로 노원마루, 도봉마루, 중랑마루예요."
    steps = [
        _reply(calls=[{"id": "c0", "name": "find_vendors", "arguments": {"sort": "reviews"}}]),
        _reply(json.dumps({"sentences": [{"text": said, "cites": ["vendor:1"]}]}, ensure_ascii=False)),
    ]  # fmt: skip
    seen: list = []

    async def chat_tools(system, messages, tools):
        seen.append([m for m in messages if m["role"] == "tool"])
        return steps.pop(0)

    async def judge(question, sentences, evidence, notes, other=None):
        assert any("노원마루" in x for x in other or [])  # 판정에도 도구 결과를 넘겨요
        return dict.fromkeys(sentences, "supported")

    monkeypatch.setattr(llm, "chat_tools", chat_tools)
    monkeypatch.setattr(agent_verify, "judge", judge)
    t = task()
    res = asyncio.run(floor_agent.loop(t, KB, trade_agent.run(t, KB)))
    assert res.why == "ok" and res.tools == ["find_vendors"]
    assert "노원마루" in seen[1][0]["content"]
    assert [x.text for x in res.part.sections[0].sentences] == [said]
    assert res.part.sections[0].sentences[0].cites == []  # 업체 번호는 근거 번호가 아니에요
    assert res.part.cards[0].kind == "vendors" and res.part.cards[0].trade == "floor"


def test_slow_vendor_read_ends_at_the_turn_deadline(monkeypatch):
    async def slow(trade, sort):
        await asyncio.sleep(5)

    async def chat_tools(system, messages, tools):
        await asyncio.sleep(0)
        return _reply(calls=[{"id": "c0", "name": "find_vendors", "arguments": {"sort": "reply"}}])

    monkeypatch.setattr(llm, "chat_tools", chat_tools)

    async def go():
        token = apps.LOOKUP.set(slow)
        until = agent_loop.UNTIL.set(asyncio.get_running_loop().time() + 0.2)
        try:
            t = task()
            return await floor_agent.loop(t, KB, trade_agent.run(t, KB))
        finally:
            agent_loop.UNTIL.reset(until)
            apps.LOOKUP.reset(token)

    res = asyncio.run(go())
    assert res.part is None and res.why == "timeout"


def test_vendor_list_is_not_shown_twice_when_the_desk_found_it(monkeypatch):
    from app.agent.v3 import context, orchestrator, turn
    from app.agent.v3.schemas import GateResult

    for name in ("structured", "chat_tools", "embed_query"):
        monkeypatch.setattr(llm, name, _down)
    g = GateResult(route="trade", trades=["floor"], confidence=None, source="context")
    got = context.Read("리뷰 많은 마루 업체", g, apps=(apps.App("vendors", ("floor",), "reviews"),))

    async def read(text, history, **k):
        return got

    def desk_part(task, _kb):
        part = Part(route="trade", trade="floor")
        part.add(templates.section(["마루 업체를 찾았어요."], route="trade", trade="floor"), "")
        part.cards.append(UiCard(kind="vendors", trade="floor", vendors=ROWS[:1]))
        return part

    async def load(trade, sort):
        raise AssertionError("담당이 찾은 업체를 다시 읽지 않아요")

    monkeypatch.setattr(context, "read", read)
    monkeypatch.setitem(orchestrator.AGENTS, "trade", desk_part)
    monkeypatch.setattr(turn, "registered", dict)
    from app.config import settings

    monkeypatch.setattr(settings, "agent_context", True)
    r = asyncio.run(
        turn.run_turn("리뷰 많은 마루 업체", CTX, kb=KB, facts=FLOOR, load_vendors=load)
    )
    assert [c.kind for c in r.answer.cards].count("vendors") == 1
    assert "app:vendors" not in r.answer.trace.parts


async def _down(*a, **k):
    raise llm.LLMError("시험: 호출 없음")
