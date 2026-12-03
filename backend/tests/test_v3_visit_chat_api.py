"""채팅 확인 카드로 실측 요청 보내기 (`POST /ai/turns`): 카드만으로는 안 보내지고 [실측 요청 보내기]를 눌러야
실측 요청 서비스로 보낸다. 취소 · 남의 공사 404 · 업체 403 · 중복 · 동시에 두 번 · 그사이 바뀐 공사 · 위조 값.
LLM 미사용 모드, LLM 호출 없음."""

import asyncio
import uuid
from datetime import date, timedelta

import pytest
from v3_kb import repo_index

from app.agent.v3 import visits
from app.agent.v3.templates import VISIT
from app.refprice.holidays import HOLIDAYS
from app.shared.clock import today_seoul
from tests.conftest import query
from tests.helpers import use
from tests.test_v3_ai_api import _at_once, ask, done
from tests.test_v3_visit_kit import add, customer, status, vendor, visit_of
from tests.test_visit_inbox import login


@pytest.fixture(autouse=True)
def repo_knowledge(monkeypatch):
    from app.knowledge import service as knowledge

    async def index(_s):
        return repo_index()

    monkeypatch.setattr(knowledge, "index", index)


def target(after: int = 3) -> date:
    """요청할 날: 오늘 + after일부터 일요일 · 공휴일이 아닌 첫날(업체 기본 영업 요일은 월 ~ 토)"""
    d = today_seoul() + timedelta(days=after)
    while d.weekday() == 6 or d in HOLIDAYS:
        d += timedelta(days=1)
    return d


def setup(api) -> tuple[str, str, str]:
    vid = vendor(api, "maru@mitjip.test", "마루와벽")
    token, pid = customer(api)
    assert add(api, pid, vid).status_code == 201
    return token, pid, vid


def here(pid: str | None) -> dict:
    return {"screen": "vendors", "project_id": pid}


def words(d: date) -> str:
    return f"마루와벽에 {d.month}월 {d.day}일 오전으로 실측 요청해 줘"


def card(api, pid: str, text: str, chat_id=None) -> tuple[dict, dict | None]:
    out = done(ask(api, text, context=here(pid), chat_id=chat_id))
    return out, next((c for c in out["answer"]["cards"] if c["kind"] == "visit_confirm"), None)


def press(api, pid: str | None, choice: dict, chat_id=None):
    button = {k: choice[k] for k in ("route", "slot", "value")}
    return ask(api, choice["text"], context=here(pid), chat_id=chat_id, button=button)


def said(out: dict) -> list[str]:
    return [t for s in out["answer"]["sections"] for t in s["sentences"]]


def result(out: dict) -> str | None:
    return next((c["result"] for c in out["answer"]["cards"] if c.get("result")), None)


def sent_rows(pid: str) -> list:
    return query("select id from visits where project_id = $1", uuid.UUID(pid))


def test_card_sends_nothing_until_send_is_pressed(api):
    _token, pid, vid = setup(api)
    day = target()
    out, c = card(api, pid, words(day))
    assert out["route"] == "guide" and c is not None, said(out)
    slot = visits.slot_text(day, "am", today_seoul())
    assert [r["cells"] for r in c["table"]["rows"]] == [
        ["공정", "도배"],  # 이름에 '마루'가 있어도 담은 업체의 공정
        ["업체", "마루와벽"],
        ["날짜", slot],
    ]
    assert [x["text"] for x in c["choices"]] == ["취소", "실측 요청 보내기"]
    assert sent_rows(pid) == []
    cancel, send = c["choices"]
    got = done(press(api, pid, cancel, out["chat_id"]))
    assert said(got) == [VISIT["cancelled"]] and result(got) == "cancelled"
    assert sent_rows(pid) == []
    got = done(press(api, pid, send, out["chat_id"]))
    assert said(got) == [f"마루와벽에 {slot} 실측 요청을 보냈어요.", VISIT["later"]]
    assert result(got) == "sent"
    assert [x["action"] for x in got["answer"]["cards"][0]["choices"]] == ["visits"]
    visit = visit_of(pid, vid)
    assert status(visit) == "picked"  # 고른 반나절로 업체 수락 기다림
    hold = query("select day, half from visit_holds where visit_id = $1::uuid", visit)
    assert [(h["day"], h["half"]) for h in hold] == [(day, "am")]
    texts = [r["text"] for r in query("select text from chat_messages order by created_at, id")]
    assert "실측 요청 보내기" in texts and VISIT["later"] in "\n".join(texts)


def test_second_press_or_new_request_sends_nothing_more(api):
    _token, pid, _vid = setup(api)
    out, c = card(api, pid, words(target()))
    send = c["choices"][1]
    assert result(done(press(api, pid, send, out["chat_id"]))) == "sent"
    again = done(press(api, pid, send, out["chat_id"]))
    assert said(again) == ["이미 실측을 요청한 업체예요."] and result(again) == "failed"
    late, none = card(api, pid, words(target(5)), out["chat_id"])
    assert none is None and said(late) == ["마루와벽에는 이미 실측을 요청했어요."]
    assert len(sent_rows(pid)) == 1


def test_someone_elses_project_is_404_and_sends_nothing(api):
    _token, pid, _vid = setup(api)
    _, c = card(api, pid, words(target()))
    other, _ = customer(api, "other@mitjip.test")
    use(api, other)
    r = press(api, pid, c["choices"][1])
    assert r.status_code == 404
    assert sent_rows(pid) == []


def test_vendor_cannot_press_the_card(api):
    _token, pid, _vid = setup(api)
    _, c = card(api, pid, words(target()))
    login(api, "maru@mitjip.test")
    r = press(api, pid, c["choices"][1])
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    assert sent_rows(pid) == []


def test_card_made_before_the_project_changed_sends_nothing(api):
    _token, pid, _vid = setup(api)
    out, c = card(api, pid, words(target()))
    query("update projects set rev = rev + 1 where id = $1", uuid.UUID(pid))
    got = done(press(api, pid, c["choices"][1], out["chat_id"]))
    assert said(got) == [VISIT["stale"]] and result(got) == "failed"
    assert sent_rows(pid) == []


def test_two_chats_pressing_at_once_send_one_request(api):
    _token, pid, _vid = setup(api)
    _, c = card(api, pid, words(target()))
    send = c["choices"][1]
    got = _at_once(lambda: press(api, pid, send), lambda: press(api, pid, send))
    assert [r.status_code for r in got] == [200, 200]  # 500이 되지 않아요
    assert sorted(result(done(r)) for r in got) == ["failed", "sent"]
    assert len(sent_rows(pid)) == 1


def test_one_chat_presses_once_at_a_time(api, monkeypatch):
    from app.visit import flow

    _token, pid, _vid = setup(api)
    out, c = card(api, pid, words(target()))
    real = flow.request

    async def slow(*a, **k):
        await asyncio.sleep(0.5)
        return await real(*a, **k)

    monkeypatch.setattr(flow, "request", slow)
    send = c["choices"][1]
    got = _at_once(*[lambda: press(api, pid, send, out["chat_id"])] * 2)
    assert sorted(r.status_code for r in got) == [200, 409]
    late = next(r for r in got if r.status_code == 409)
    assert late.json()["error"]["code"] == "in_progress"
    assert len(sent_rows(pid)) == 1


def _forged(vid: str) -> list[tuple[str | None, str]]:
    sunday = today_seoul() + timedelta(days=(6 - today_seoul().weekday()) % 7 or 7)
    return [
        (None, VISIT["bad"]),
        (f"dobae:{vid}:{target()}:night@1", VISIT["bad"]),
        (f"kitchen:{vid}:{target()}:am@1", VISIT["bad"]),
        (visits.value("dobae", uuid.uuid4(), target(), "am", 1), "담은 업체에만 요청할 수 있어요."),
        (visits.value("dobae", uuid.UUID(vid), today_seoul(), "am", 1), VISIT["day_gone"]),
        (
            visits.value("dobae", uuid.UUID(vid), sunday, "am", 1),
            "그 업체가 받을 수 없는 날이에요.",
        ),
    ]


def test_forged_or_unusable_values_send_nothing(api):
    _token, pid, vid = setup(api)
    for value, line in _forged(vid):
        button = {"route": "guide", "slot": visits.SEND, "value": value}
        got = done(ask(api, "실측 요청 보내기", context=here(pid), button=button))
        assert said(got)[0].startswith(line) and result(got) == "failed", (value, said(got))
    button = {"route": "guide", "slot": visits.SEND, "value": None}
    got = done(ask(api, "실측 요청 보내기", context=here(None), button=button))
    assert said(got) == [VISIT["no_project"]]
    assert sent_rows(pid) == []
