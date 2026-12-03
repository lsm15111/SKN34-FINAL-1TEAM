"""AI 칸 API (`/ai/*`): 로그인 · 역할 · 남의 것 404 · SSE · 저장 · 같은 키 · 동시 저장 409 · 되묻기 칸 ·
로그인 전 자주 묻는 질문 · 입력 한도. LLM_LIVE=false(LLM 미사용 모드), LLM 호출 없음.
"""

import asyncio
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import asyncpg
import pytest
from conftest import TEST_DSN, query
from helpers import make_admin, signup, upload, use
from redis.exceptions import RedisError
from v3_kb import repo_index

from tests.test_project import body as project_body

Q = "합지랑 실크 중에 뭐로 해야 해요?"


@pytest.fixture(autouse=True)
def repo_knowledge(monkeypatch):
    """시험 DB에는 지식 자료를 넣지 않으니, 운영과 같은 CSV로 만든 색인을 넘긴다(DB 적재본과 같은 규칙)."""
    from app.knowledge import service as knowledge

    async def index(_s):
        return repo_index()

    monkeypatch.setattr(knowledge, "index", index)


def events(body: str) -> list[tuple[str, dict]]:
    out = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in lines:
            out.append((lines["event"], json.loads(lines["data"])))
    return out


def ask(api, text=Q, key=None, **over):
    body = {"client_key": key or uuid.uuid4().hex, "text": text, **over}
    return api.post("/ai/turns", json=body)


def done(r) -> dict:
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/event-stream")
    ev = events(r.text)
    assert ev[-1][0] == "done"
    return ev[-1][1]


def test_login_and_customer_role_are_required(api):
    assert ask(api).status_code == 401
    use(api, make_admin(api))
    assert ask(api).status_code == 403


def test_turn_streams_sentences_then_done_and_saves_masked_question(api):
    use(api, signup(api))
    r = ask(api, text="제 번호 010-1234-5678이에요. " + Q)
    ev = events(r.text)
    names = [e for e, _ in ev]
    assert names[0] == "token" and names[-1] == "done"
    out = ev[-1][1]
    assert out["mode"] == "free" and out["route"] == "trade"
    assert out["rev"] == 2 and out["chat_id"]
    sec = out["answer"]["sections"]
    assert sec and sec[0]["source"] == "card"
    assert all("url" not in s for x in sec for s in x["sources"])  # 출처는 이름 · 종류만
    assert "trace" not in out["answer"]
    # 문장 순서: 결론 한 줄 → 묶음 문장 → 모르는 것 → 업체에 요청할 말
    a = out["answer"]
    said = [d["text"] for e, d in ev if e == "token"]
    assert said == [
        *([a["lead"]] if a["lead"] else []),
        *(t for x in sec for t in x["sentences"]),
        *a["unknown"],
        *a["vendor"],
    ]
    rows = query("select role, text from chat_messages order by role desc")
    assert [r["role"] for r in rows] == ["user", "assistant"]
    assert "010-1234-5678" not in rows[0]["text"]


def test_turn_streams_lead_first_and_vendor_lines_last(api):
    use(api, signup(api))
    ev = events(ask(api, text="퍼티 작업이 뭐야?").text)
    a = ev[-1][1]["answer"]
    assert a["lead"] and len(a["vendor"]) == 2
    said = [d for e, d in ev if e == "token"]
    assert said[0] == {"section": None, "text": a["lead"]}
    assert said[-2:] == [{"section": None, "text": t} for t in a["vendor"]]


def test_account_with_four_spaces_is_masked_in_saved_ai_thread(api):
    use(api, signup(api))
    number = "123456789012"  # 시험용 숫자
    question = f"제 계좌는 국민은행    {number} 입니다. {Q}"
    chat_id = done(ask(api, text=question))["chat_id"]

    saved = api.get(f"/ai/threads/{chat_id}")
    assert saved.status_code == 200, saved.text
    messages = saved.json()["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[0]["text"] == f"제 계좌는 국민은행    (계좌 가림) 입니다. {Q}"
    assert number not in messages[0]["text"]


def test_same_client_key_returns_first_answer_without_saving_twice(api):
    use(api, signup(api))
    a = done(ask(api, key="same-key-123"))
    b = done(ask(api, key="same-key-123"))
    assert a == b
    assert query("select count(*) as n from chat_messages")[0]["n"] == 2


def test_follow_up_and_slot_answer_clear_waiting(api):
    use(api, signup(api))
    first = done(ask(api))
    assert first["answer"]["ask"]["slot"] == "dobae.grade"
    cid = first["chat_id"]
    assert query("select waiting from chats where id = $1", uuid.UUID(cid))[0]["waiting"] == "trade"
    btn = {"route": "trade", "trade": "dobae", "slot": "dobae.grade", "value": "세 놓을 집"}
    second = done(ask(api, text="세 놓을 집", chat_id=cid, button=btn))
    assert second["rev"] == 3 and second["answer"]["ask"] is None
    assert query("select waiting from chats where id = $1", uuid.UUID(cid))[0]["waiting"] is None


def test_someone_elses_chat_and_missing_project_are_404(api):
    use(api, signup(api, "a@mitjip.test"))
    cid = done(ask(api))["chat_id"]
    use(api, signup(api, "b@mitjip.test"))
    assert ask(api, chat_id=cid).status_code == 404
    assert api.get(f"/ai/threads/{cid}").status_code == 404
    r = ask(api, context={"screen": "standard", "project_id": str(uuid.uuid4())})
    assert r.status_code == 404


def test_stale_rev_is_409_and_saves_nothing(api, monkeypatch):
    use(api, signup(api))
    cid = done(ask(api))["chat_id"]
    from app.agent.v3 import turn as turn_mod

    real = turn_mod.run_turn

    async def racing(*a, **k):
        out = await real(*a, **k)
        conn = await asyncpg.connect(TEST_DSN)  # 다른 질문이 먼저 저장됨
        try:
            await conn.execute("update chats set rev = rev + 1 where id = $1", uuid.UUID(cid))
        finally:
            await conn.close()
        return out

    monkeypatch.setattr(turn_mod, "run_turn", racing)
    r = ask(api, text="도배 곰팡이는 왜 생겨요?", chat_id=cid)
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "conflict"
    assert query("select count(*) as n from chat_messages")[0]["n"] == 2


def _slow_turn(monkeypatch) -> list[str]:
    """답을 천천히 만들고 만들기 시작한 질문을 적어 둔다(LLM 호출 수를 세는 자리)."""
    from app.agent.v3 import turn as turn_mod

    real, made = turn_mod.run_turn, []

    async def slow(text, *a, **k):
        made.append(text)
        await asyncio.sleep(0.5)
        return await real(text, *a, **k)

    monkeypatch.setattr(turn_mod, "run_turn", slow)
    return made


def _at_once(*calls):
    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return [x.result() for x in [pool.submit(c) for c in calls]]


def test_same_request_twice_at_once_makes_one_answer(api, monkeypatch):
    use(api, signup(api))
    made = _slow_turn(monkeypatch)
    got = _at_once(*[lambda: ask(api, key="same-key-123")] * 2)
    assert sorted(r.status_code for r in got) == [200, 409] and len(made) == 1
    late = next(r for r in got if r.status_code == 409)
    assert late.json()["error"]["code"] == "in_progress"
    assert query("select count(*) as n from chats")[0]["n"] == 1
    # 답이 나온 뒤 같은 키로 다시 보내면 처음 답
    first = done(next(r for r in got if r.status_code == 200))
    assert done(ask(api, key="same-key-123")) == first and len(made) == 1


def test_one_chat_answers_one_question_at_a_time(api, monkeypatch):
    use(api, signup(api))
    cid = done(ask(api))["chat_id"]
    made = _slow_turn(monkeypatch)
    got = _at_once(
        lambda: ask(api, text="도배 곰팡이는 왜 생겨요?", chat_id=cid),
        lambda: ask(api, text="초배가 뭐예요?", chat_id=cid),
    )
    assert sorted(r.status_code for r in got) == [200, 409] and len(made) == 1
    assert query("select count(*) as n from chat_messages")[0]["n"] == 4
    assert done(ask(api, text="초배가 뭐예요?", chat_id=cid))["rev"] == 4  # 답이 나오면 풀려요


def test_other_chats_are_answered_at_the_same_time(api, monkeypatch):
    use(api, signup(api))
    made = _slow_turn(monkeypatch)
    got = _at_once(lambda: ask(api), lambda: ask(api, text="초배가 뭐예요?"))
    assert [r.status_code for r in got] == [200, 200] and len(made) == 2


def test_chat_can_be_asked_again_after_an_error(api, monkeypatch):
    use(api, signup(api))
    cid = done(ask(api))["chat_id"]
    from app.agent.v3 import turn as turn_mod

    with monkeypatch.context() as m:

        async def broken(*a, **k):
            raise RuntimeError("시험용 오류")

        m.setattr(turn_mod, "run_turn", broken)
        assert ask(api, chat_id=cid).status_code == 500
    assert ask(api, chat_id=cid).status_code == 200


def test_answers_without_redis(api, monkeypatch):
    use(api, signup(api))

    class Down:
        def lock(self, *a, **k):
            return self

        async def down(self, *a, **k):
            raise RedisError

        acquire = release = get = set = delete = down

    monkeypatch.setattr("app.queue.redis", Down())
    assert done(ask(api))["rev"] == 2


@pytest.mark.parametrize("text", ["", "가" * 1001])
def test_text_length_is_limited(api, text):
    use(api, signup(api))
    assert ask(api, text=text).status_code == 422


def test_threads_list_and_detail(api):
    use(api, signup(api))
    cid = done(ask(api))["chat_id"]
    rows = api.get("/ai/threads").json()
    assert rows[0]["chat_id"] == cid and rows[0]["preview"].startswith("합지랑")
    d = api.get(f"/ai/threads/{cid}").json()
    assert [m["role"] for m in d["messages"]] == ["user", "assistant"] and d["rev"] == 2
    assert api.get(f"/ai/threads?project_id={uuid.uuid4()}").status_code == 404


def test_guest_faq_needs_no_login_and_reads_cards_only(api):
    api.cookies.clear()
    r = api.get("/ai/faq")
    assert r.status_code == 200
    chips = r.json()
    assert len(chips) >= 3 and all(c["sentences"] for c in chips)
    assert "표준견적서는 업체 견적이에요?" in [c["question"] for c in chips]


def _project(api) -> str:
    photo = upload(api).json()["id"]
    r = api.post("/projects", json=project_body([photo]))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_project_screen_chat_is_tied_to_that_project(api):
    use(api, signup(api, "p@mitjip.test"))
    pid = _project(api)
    cid = done(ask(api, context={"screen": "standard", "project_id": pid}))["chat_id"]
    assert (
        str(query("select project_id from chats where id = $1", uuid.UUID(cid))[0]["project_id"])
        == pid
    )
    other = done(ask(api))["chat_id"]  # 공사 밖에서 연 대화는 공사 칸이 비어요
    assert (
        query("select project_id from chats where id = $1", uuid.UUID(other))[0]["project_id"]
        is None
    )
    assert [r["chat_id"] for r in api.get(f"/ai/threads?project_id={pid}").json()] == [cid]
    assert {r["chat_id"] for r in api.get("/ai/threads").json()} == {cid, other}
    # 공사 없이 시작한 대화를 공사 화면에서 이어 물으면 그 공사가 적혀요
    done(
        ask(
            api,
            text="도배 곰팡이는 왜 생겨요?",
            chat_id=other,
            context={"screen": "standard", "project_id": pid},
        )
    )
    assert len(api.get(f"/ai/threads?project_id={pid}").json()) == 2


def test_chat_of_one_project_is_not_continued_in_another(api, monkeypatch):
    use(api, signup(api, "two@mitjip.test"))
    a, b = _project(api), _project(api)
    cid = done(ask(api, context={"screen": "standard", "project_id": a}))["chat_id"]
    from app.agent.v3 import turn as turn_mod

    with monkeypatch.context() as m:

        async def never(*_a, **_k):
            raise AssertionError("다른 공사 질문으로 답을 만들면 안 돼요")

        m.setattr(turn_mod, "run_turn", never)
        r = ask(
            api,
            text="견적 합계 얼마예요?",
            chat_id=cid,
            context={"screen": "standard", "project_id": b},
        )
    # 남의 대화 · 없는 대화와 같은 응답
    assert r.status_code == 404 and r.json() == ask(api, chat_id=str(uuid.uuid4())).json()
    assert str(query("select project_id from chats")[0]["project_id"]) == a
    assert query("select count(*) as n from chat_messages")[0]["n"] == 2
    # 같은 공사로는 이어 물어요
    more = ask(
        api, text="초배가 뭐예요?", chat_id=cid, context={"screen": "standard", "project_id": a}
    )
    assert done(more)["chat_id"] == cid


def test_someone_elses_project_is_404_and_writes_no_chat(api):
    use(api, signup(api, "owner@mitjip.test"))
    pid = _project(api)
    use(api, signup(api, "other@mitjip.test"))
    before = query("select count(*) as n from chats")[0]["n"]
    assert ask(api, context={"screen": "standard", "project_id": pid}).status_code == 404
    assert query("select count(*) as n from chats")[0]["n"] == before
    assert api.get(f"/ai/threads?project_id={pid}").status_code == 404


@pytest.mark.parametrize(
    ("on", "mode", "want"), [(True, "llm", 4), (False, "llm", 0), (True, "free", 0)]
)
def test_past_of_this_chat_only_goes_to_the_reading(api, monkeypatch, on, mode, want):
    from app.agent.v3 import turn as turn_mod
    from app.chat import service
    from app.config import settings

    use(api, signup(api))
    done(ask(api, text="초배가 뭐예요?"))  # 다른 대화
    cid = done(ask(api, text="제 번호 010-1234-5678이에요. " + Q))["chat_id"]
    done(ask(api, text="도배 곰팡이는 왜 생겨요?", chat_id=cid))
    real, seen = turn_mod.run_turn, []

    async def spy(text, ctx, *, history=None, **k):
        seen.append(history)
        return await real(text, ctx.model_copy(update={"mode": "free"}), **k)

    monkeypatch.setattr(turn_mod, "run_turn", spy)
    monkeypatch.setattr(service, "mode", lambda: mode)
    monkeypatch.setattr(settings, "agent_context", on)
    done(ask(api, text="그건 왜요?", chat_id=cid))
    assert len(seen[0]) == want
    if want:
        assert [t.role for t in seen[0]] == ["user", "assistant"] * 2
        assert "010-1234-5678" not in seen[0][0].text and Q in seen[0][0].text
        assert seen[0][2].text == "도배 곰팡이는 왜 생겨요?"


def test_memo_stays_with_the_chat_and_goes_to_the_next_turn(api, monkeypatch):
    from app.agent.v3 import turn as turn_mod
    from app.chat import service
    from app.config import settings

    use(api, signup(api))
    real, seen = turn_mod.run_turn, []
    memo = ("반려동물: 고양이 두 마리",)

    async def spy(text, ctx, *, memo=(), **k):
        seen.append(memo)
        res = await real(text, ctx.model_copy(update={"mode": "free"}), **k)
        return replace(res, brief=("반려동물: 고양이 두 마리",))

    monkeypatch.setattr(turn_mod, "run_turn", spy)
    monkeypatch.setattr(service, "mode", lambda: "llm")
    monkeypatch.setattr(settings, "agent_context", True)
    cid = done(ask(api, text="고양이 두 마리 키워요. " + Q))["chat_id"]
    done(ask(api, text="그건 왜요?", chat_id=cid))
    assert seen == [(), memo]
    row = query("select memo, rev from chats where id = $1", uuid.UUID(cid))[0]
    assert row["memo"] == list(memo) and row["rev"] == 3


def test_opted_in_trade_reads_only_active_vectors(api, monkeypatch):
    from helpers import knowledge_chunk, knowledge_version

    from app.agent import llm
    from app.agent.v3.specialists import registered
    from app.chat import service

    active = knowledge_version("dobae-vector-active")
    inactive = knowledge_version("dobae-vector-inactive", False)
    knowledge_chunk(
        active, "K9000", "도배 전에 벽의 곰팡이와 습기를 확인합니다.", embedding=[1, 0, 0]
    )
    knowledge_chunk(inactive, "K9001", "도배 전에 다른 기준을 확인합니다.", embedding=[1, 0, 0])
    seen = []
    calls = []
    specialist = registered()["dobae"]
    assert specialist.retrieve is not None

    async def embed(question):
        calls.append(question)
        return "test-model", [1.0, 0.0, 0.0]

    async def no_rewrite(*args, **kwargs):
        raise llm.LLMError("test")

    def retrieve(kb, question):
        seen.extend(kb.vector_rids.get(("dobae", question), ()))
        return specialist.retrieve(kb, question)

    monkeypatch.setitem(
        registered(),
        "dobae",
        replace(specialist, retrieve=retrieve, vector_query=lambda question: question),
    )
    monkeypatch.setattr(service, "mode", lambda: "llm")
    monkeypatch.setattr(llm, "embed_query", embed)
    monkeypatch.setattr(llm, "structured", no_rewrite)
    use(api, signup(api))

    out = done(ask(api, text="곰팡이가 있는 벽지는 어떻게 도배해요?"))
    assert out["route"] == "trade"
    assert len(calls) == 1
    assert seen == ["dobae-vector-active/K9000"]


def test_turn_read_by_context_is_saved_without_a_confidence(api, monkeypatch):
    from app.agent.v3 import context
    from app.agent.v3.schemas import GateResult
    from app.chat import service
    from app.config import settings

    async def read(text, history, **k):
        return context.Read(
            text, GateResult(route="guide", confidence=None, source="context"), "thanks"
        )

    monkeypatch.setattr(context, "read", read)
    monkeypatch.setattr(service, "mode", lambda: "llm")
    monkeypatch.setattr(settings, "agent_context", True)
    use(api, signup(api))
    cid = done(ask(api, text="고마워요"))["chat_id"]
    row = query(
        "select intent_label, intent_source, intent_confidence from chat_messages"
        " where chat_id = $1 and role = 'user'",
        uuid.UUID(cid),
    )[0]
    assert (row["intent_label"], row["intent_source"]) == ("orchestrator", "context")
    assert row["intent_confidence"] is None


def test_pick_button_answers_with_vendors_the_calc_engine_picked(api):
    """'업체 골라 줘' 단추: 서버가 이 집 업체를 읽어 계산 엔진 차례로 고르고, 담기는 하지 않는다."""
    from tests.test_v3_visit_kit import customer, vendor
    from tests.test_visit_request import listed

    ids = {vendor(api, "maru@mitjip.test", "마루와벽"), vendor(api, "gyeol@mitjip.test", "결도배")}
    listed(api, "hangyeol@mitjip.test", "한결인테리어")  # 가견적이 없으면 고르지 않아요
    _, pid = customer(api)
    button = {"route": "guide", "trade": "dobae", "slot": "app.pick_vendors"}
    out = done(
        ask(api, "도배 업체", context={"screen": "vendors", "project_id": pid}, button=button)
    )
    card = next(c for c in out["answer"]["cards"] if c["kind"] == "vendor_pick")
    assert card["trade"] == "dobae" and {v["vendor_id"] for v in card["vendors"]} == ids
    order = [(-sum(c["ok"] for c in v["checks"]), v["estimate_total"]) for v in card["vendors"]]
    assert order == sorted(order)  # 맞춘 기준 수 → 가견적 낮은 순
    assert card["vendors"][0]["checks"][0]["key"] == "estimate"
    got = api.get(f"/projects/{pid}/vendors", params={"trade": "dobae"}).json()
    assert got["shortlist"] == {"count": 0, "left": 3}  # AI는 담지 않아요


def test_list_button_reads_the_asked_order_and_links_each_vendor(api, monkeypatch):
    """업체 목록 단추(리뷰 많은 순): 서버가 그 차례로 읽고 업체마다 상세 화면 단추를 붙인다."""
    from decimal import Decimal

    from app.vendor.schemas import RatingOut
    from app.visit import service as visit_service
    from tests.test_v3_visit_kit import customer, vendor

    few = vendor(api, "maru@mitjip.test", "마루와벽")
    many = vendor(api, "gyeol@mitjip.test", "결도배")
    _, pid = customer(api)
    counts = {uuid.UUID(few): 1, uuid.UUID(many): 9}

    async def rating_of(s, ids):
        return {
            i: RatingOut(avg=Decimal("4.5"), count=counts.get(i, 0), done_count=0, tags={})
            for i in ids
        }

    monkeypatch.setattr(visit_service, "rating_of", rating_of)
    button = {"route": "guide", "trade": "dobae", "slot": "app.vendors", "value": "reviews|"}
    out = done(
        ask(api, "도배 업체", context={"screen": "vendors", "project_id": pid}, button=button)
    )
    card = next(c for c in out["answer"]["cards"] if c["kind"] == "vendors")
    assert card["title"] == "도배 업체 · 리뷰 많은 순"
    assert [v["vendor_id"] for v in card["vendors"]] == [many, few]
    links = [(c["value"], c["trade"]) for c in card["choices"] if c["action"] == "vendor"]
    assert links == [(many, "dobae"), (few, "dobae")]
    got = api.get(f"/projects/{pid}/vendors", params={"trade": "dobae"}).json()
    assert got["shortlist"]["count"] == 0
