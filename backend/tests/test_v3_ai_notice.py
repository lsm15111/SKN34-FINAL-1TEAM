"""AI 대화 알림 줄: 업체 응답 · 견적 도착 같은 주요 알림이 그 공사 AI 대화에 답 줄 하나로 남는다.
같은 알림은 한 번만 · 고객 공사 주인에게만 · 코드가 만든 글만(업체가 쓴 말 · 고객 정보 없음) · 답을 만드는
사이에 와도 질문을 잃지 않음 · commit 뒤 ai_notice 신호. LLM 미사용 모드, LLM 호출 없음."""

import json
import uuid

import pytest
import redis
from v3_kb import repo_index

from app.db import SessionLocal
from app.notify import catalog
from app.notify import service as notify_service
from app.realtime.service import stream_key
from tests.conftest import REDIS_URL, query
from tests.helpers import signup, use
from tests.test_v3_ai_api import ask, done
from tests.test_v3_visit_kit import (
    CUSTOMER_NAME,
    PHONE,
    answer,
    choose,
    customer,
    handle,
    offered,
    requested,
    run,
    user_id,
    vendor,
)
from tests.test_vendor_quote import FULL, doc
from tests.test_visit_inbox import login

QUOTE_BODY = "마루와벽이 실측 견적서를 보냈어요 · 도배"


@pytest.fixture(autouse=True)
def repo_knowledge(monkeypatch):
    from app.knowledge import service as knowledge

    async def index(_s):
        return repo_index()

    monkeypatch.setattr(knowledge, "index", index)


def here(pid: str) -> dict:
    return {"screen": "visits", "project_id": pid}


def lines(pid: str) -> list[dict]:
    """그 공사 AI 대화의 줄을 오래된 것부터 (같은 턴이면 질문 먼저)"""
    rows = query(
        "select m.turn, m.role, m.text, m.notice_kind, m.link, m.action_label, m.follow_prompt"
        " from chat_messages m join chats c on c.id = m.chat_id"
        " where c.project_id = $1 order by m.turn, m.role desc",
        uuid.UUID(pid),
    )
    return [dict(r) for r in rows]


def notices(pid: str) -> list[dict]:
    return [x for x in lines(pid) if x["notice_kind"]]


def add(uid, pid, *, kind="quote_sent", key="quote:1", body=QUOTE_BODY, link=None) -> bool:
    async def go():
        async with SessionLocal() as s:
            new = await notify_service.add(
                s,
                user_id=uid,
                kind=kind,
                body=body,
                link=link or f"/projects/{pid}/quotes?trade=dobae",
                dedup_key=key,
                project_id=uuid.UUID(str(pid)) if pid else None,
            )
            await s.commit()
            return new

    return run(go())


def count(table: str) -> int:
    return query(f"select count(*) as n from {table}")[0]["n"]


def test_vendor_answer_leaves_one_notice_in_that_project_chat(api):
    f = offered(api)
    (chat,) = query("select id, rev, project_id from chats")
    assert str(chat["project_id"]) == f["pid"] and chat["rev"] == 2
    (n,) = lines(f["pid"])
    assert (n["turn"], n["role"], n["notice_kind"]) == (1, "assistant", "visit_offered")
    assert n["text"] == "도배 · 마루와벽이 기간을 보냈어요. 날짜를 골라 주세요"
    assert n["link"] == f"/projects/{f['pid']}/visits/{f['visit']}?trade=dobae"
    assert (n["action_label"], n["follow_prompt"]) == ("날짜 고르기", None)
    got = api.get(f"/ai/threads/{chat['id']}").json()
    (m,) = got["messages"]
    assert got["rev"] == 2 and m.pop("follow_button") is None and m == {k: n[k] for k in m}
    assert [x["chat_id"] for x in api.get(f"/ai/threads?project_id={f['pid']}").json()] == [
        str(chat["id"])
    ]


def test_same_notice_twice_leaves_one_line(api):
    _token, pid = customer(api)
    me = user_id("home@mitjip.test")
    assert add(me, pid) is True
    assert add(me, pid) is False
    assert len(notices(pid)) == 1 and query("select rev from chats")[0]["rev"] == 2


def test_other_kinds_no_project_or_not_owner_leave_nothing(api):
    _token, pid = customer(api)
    me = user_id("home@mitjip.test")
    signup(api, "other@mitjip.test")
    other = user_id("other@mitjip.test")
    late = f"/projects/{pid}/visits?trade=dobae"
    assert add(me, pid, kind="quote_late", key="a", body="실측 견적서가 늦어요", link=late)
    assert add(me, None, key="b", link=f"/projects/{pid}/quotes?trade=dobae")
    assert add(other, pid, key="c")
    assert count("notifications") == 3 and count("chats") == 0


def test_quote_arrival_leaves_a_line_with_one_button(api):
    f = offered(api)
    assert choose(api, f["pid"], f["visit"]).status_code == 200
    login(api, f["email"])
    qurl = f"/vendor/visits/{f['visit']}/quote"
    assert api.put(qurl, json={"file_ids": [doc(api)], **FULL}).status_code == 200
    assert api.post(f"{qurl}/send").status_code == 200
    got = notices(f["pid"])
    assert [n["notice_kind"] for n in got] == ["visit_offered", "visit_booked", "quote_sent"]
    assert [n["turn"] for n in got] == [1, 2, 3] and count("chats") == 1
    q = got[-1]
    assert q["text"] == "도배 · 마루와벽이 실측 견적서를 보냈어요"
    assert (q["link"], q["action_label"], q["follow_prompt"]) == (
        f"/projects/{f['pid']}/quotes?trade=dobae",
        "견적서 확인하기",
        None,
    )


def test_notice_joins_the_latest_project_chat_and_next_question_follows(api):
    f = requested(api)
    cid = done(ask(api, "실측은 돈이 들어요?", context=here(f["pid"])))["chat_id"]
    memo = ["반려동물: 고양이 두 마리"]
    query("update chats set memo = $1", memo)
    login(api, f["email"])
    assert answer(api, f["visit"]).status_code == 200
    use(api, f["token"])
    assert count("chats") == 1 and query("select memo from chats")[0]["memo"] == memo
    got = api.get(f"/ai/threads/{cid}").json()
    assert got["rev"] == 3
    assert [(m["turn"], m["role"], m["notice_kind"]) for m in got["messages"]] == [
        (1, "user", None),
        (1, "assistant", None),
        (2, "assistant", "visit_offered"),
    ]
    assert done(ask(api, "초배가 뭐예요?", chat_id=cid, context=here(f["pid"])))["rev"] == 4
    assert [(x["turn"], x["role"]) for x in lines(f["pid"])][-2:] == [(3, "user"), (3, "assistant")]


def test_notice_while_answering_keeps_the_question(api, monkeypatch):
    """답을 만드는 사이(rev를 읽은 뒤 · 저장 전) 알림이 먼저 저장돼도 500 · 409 없이 질문 · 답이 그 뒤에 남는다."""
    from app.agent.v3 import turn as turn_mod

    f = requested(api)
    pid = f["pid"]
    me = user_id("home@mitjip.test")
    cid = done(ask(api, "실측은 돈이 들어요?", context=here(pid)))["chat_id"]
    real = turn_mod.run_turn

    async def racing(*a, **k):
        out = await real(*a, **k)
        async with SessionLocal() as s:
            await notify_service.add(
                s,
                user_id=me,
                kind="quote_sent",
                body=QUOTE_BODY,
                link=f"/projects/{pid}/quotes?trade=dobae",
                dedup_key="quote:race",
                project_id=uuid.UUID(pid),
            )
            await s.commit()
        return out

    monkeypatch.setattr(turn_mod, "run_turn", racing)
    out = done(ask(api, "초배가 뭐예요?", chat_id=cid, context=here(pid)))
    assert out["chat_id"] == cid and out["rev"] == 4
    got = lines(pid)
    assert [(x["turn"], x["role"], x["notice_kind"]) for x in got] == [
        (1, "user", None),
        (1, "assistant", None),
        (2, "assistant", "quote_sent"),
        (3, "user", None),
        (3, "assistant", None),
    ]
    assert got[3]["text"] == "초배가 뭐예요?"


def test_decline_notice_has_no_vendor_words_or_customer_details(api):
    f = requested(api)
    login(api, f["email"])
    mark = "현장메모표시"
    r = api.post(
        f"/vendor/visits/{f['visit']}/decline",
        json={"code": "other", "note": f"{mark} {CUSTOMER_NAME} 고객 {PHONE}"},
    )
    assert r.status_code == 200, r.text
    (n,) = lines(f["pid"])
    assert n["text"] == "도배 · 마루와벽이 이번 요청을 받지 못해요 · 다른 업체를 담아 주세요"
    assert (n["action_label"], n["follow_prompt"]) == ("실측 요청 보기", "다른 도배 업체 찾아 줘")
    use(api, f["token"])
    (chat,) = query("select id from chats")
    shown = api.get(f"/ai/threads/{chat['id']}").text
    for bad in (mark, CUSTOMER_NAME, PHONE):
        assert bad not in shown and all(bad not in str(v) for v in n.values())
    assert "마루와벽" not in n["follow_prompt"]


def test_follow_question_lists_that_trade_vendors_without_llm(api):
    """이어 묻기는 업체 목록 앱 단추와 같이 가서 관문 · 문맥 해석 없이 그 공종 업체 카드가 나온다."""
    other = vendor(api, "gyeol@mitjip.test", "결도배")
    f = requested(api)
    login(api, f["email"])
    r = api.post(f"/vendor/visits/{f['visit']}/decline", json={"code": "other"})
    assert r.status_code == 200, r.text
    use(api, f["token"])
    (chat,) = query("select id from chats")
    (m,) = api.get(f"/ai/threads/{chat['id']}").json()["messages"]
    want = {"route": "guide", "trade": "dobae", "slot": "app.vendors", "value": None}
    assert m["follow_button"] == want
    r = ask(
        api,
        m["follow_prompt"],
        chat_id=str(chat["id"]),
        context=here(f["pid"]),
        button=m["follow_button"],
    )
    out = done(r)
    assert out["route"] == "guide" and out["rev"] == 3
    (card,) = [c for c in out["answer"]["cards"] if c["kind"] == "vendors"]
    assert card["trade"] == "dobae" and other in [v["vendor_id"] for v in card["vendors"]]


def test_reply_expired_job_leaves_a_line_with_a_follow_question(api):
    from datetime import timedelta

    f = requested(api)
    due = query("select reply_due_at from visits")[0]["reply_due_at"]
    handle("visit_reply_due", f["visit"], due + timedelta(minutes=1))
    (n,) = lines(f["pid"])
    assert n["notice_kind"] == "visit_reply_expired"
    assert n["text"].startswith("도배 · 마루와벽이 48시간 안에 답하지 않았어요")
    assert n["link"] == f"/projects/{f['pid']}/visits?trade=dobae"
    assert n["follow_prompt"] == "다른 도배 업체 찾아 줘"


def test_notice_failure_keeps_the_vendor_answer(api, monkeypatch):
    """알림 줄을 못 써도(여기서는 CHECK 위반) 업체 답 · 화면 알림은 저장되고 대화는 생기지 않는다."""

    def bad(kind, body, link):
        return catalog.ChatLine(text=body, link="//other.example", action="보기", follow=None)

    monkeypatch.setattr(catalog, "chat_line", bad)
    f = requested(api)
    login(api, f["email"])
    assert answer(api, f["visit"]).status_code == 200
    assert query("select status from visits")[0]["status"] == "offered"
    assert query("select kind from notifications where kind = 'visit_offered'")
    assert count("chats") == 0 and count("chat_messages") == 0


def test_notice_chat_is_only_for_its_customer(api):
    f = offered(api)
    (chat,) = query("select id from chats")
    use(api, signup(api, "other@mitjip.test"))
    assert api.get(f"/ai/threads/{chat['id']}").status_code == 404
    assert api.get(f"/ai/threads?project_id={f['pid']}").status_code == 404
    login(api, f["email"])
    assert api.get(f"/ai/threads/{chat['id']}").status_code == 403


def test_notice_wakes_only_the_customer_after_commit(api):
    f = requested(api)
    login(api, f["email"])
    assert answer(api, f["visit"]).status_code == 200
    (chat,) = query("select id from chats")
    r = redis.Redis.from_url(REDIS_URL)

    def events(uid) -> list[tuple[str, dict]]:
        return [(e[b"e"].decode(), json.loads(e[b"d"])) for _, e in r.xrange(stream_key(uid))]

    want = {"chat_id": str(chat["id"]), "project_id": f["pid"], "kind": "visit_offered"}
    assert [d for e, d in events(user_id("home@mitjip.test")) if e == "ai_notice"] == [want]
    assert all(e != "ai_notice" for e, _ in events(uuid.UUID(f["vendor"])))


def test_notice_goes_into_the_next_reading_as_an_app_line(api, monkeypatch):
    from app.agent.v3 import turn as turn_mod
    from app.chat import service
    from app.config import settings

    f = requested(api)
    cid = done(ask(api, "실측은 돈이 들어요?", context=here(f["pid"])))["chat_id"]
    login(api, f["email"])
    assert answer(api, f["visit"]).status_code == 200
    use(api, f["token"])
    real, seen = turn_mod.run_turn, []

    async def spy(text, ctx, *, history=None, **k):
        seen.append(history)
        return await real(text, ctx.model_copy(update={"mode": "free"}), **k)

    monkeypatch.setattr(turn_mod, "run_turn", spy)
    monkeypatch.setattr(service, "mode", lambda: "llm")
    monkeypatch.setattr(settings, "agent_context", True)
    done(ask(api, "날짜는 언제까지 골라요?", chat_id=cid, context=here(f["pid"])))
    assert [t.role for t in seen[0]] == ["user", "assistant", "assistant"]
    assert seen[0][2].text == "도배 · 마루와벽이 기간을 보냈어요. 날짜를 골라 주세요"
