"""턴 앞단 준비(공종 해석 · 자료 검색): 함께 보내기 · 같은 검색어 한 번 · 실패는 그 몫만. LLM 호출 없음, DB 없음."""

import asyncio
import logging
import uuid
from dataclasses import replace
from datetime import date
from types import SimpleNamespace

from v3_kb import repo_kb

from app.agent import llm
from app.agent.v3 import turn
from app.agent.v3.answer import Task
from app.agent.v3.schemas import TurnContext

KB = repo_kb()
CTX = TurnContext(user_id=uuid.uuid4(), today=date(2026, 11, 19), mode="llm")


def task(text: str, code: str, **kw) -> Task:
    return Task(text=text, route="trade", trades=[code], policy=[], ctx=CTX, **kw)


def specialists(monkeypatch, **by_code):
    found = {
        code: SimpleNamespace(interpret_question=interpret, vector_query=query)
        for code, (interpret, query) in by_code.items()
    }
    monkeypatch.setattr(turn, "registered", lambda: found)


def test_interpretations_and_searches_wait_together(monkeypatch):
    seen = {"now": 0, "peak": 0}

    async def hold():
        seen["now"] += 1
        seen["peak"] = max(seen["peak"], seen["now"])
        await asyncio.sleep(0.05)
        seen["now"] -= 1

    async def interpret(text, *, context=""):
        await hold()
        return f"해석 {text}"

    async def lookup(query):
        await hold()
        return (f"근거 {query}",)

    specialists(monkeypatch, dobae=(interpret, lambda t: t), floor=(interpret, lambda t: t))
    tasks = [task("도배 질문", "dobae"), task("바닥 질문", "floor")]
    kb = asyncio.run(turn._prepare(tasks, KB, "", None, before_split={}, lookup=lookup))

    assert seen["peak"] == 4  # 해석 둘 · 검색 둘이 한꺼번에
    assert kb.interpretations == {
        ("dobae", "도배 질문"): "해석 도배 질문",
        ("floor", "바닥 질문"): "해석 바닥 질문",
    }
    assert kb.vector_rids == {
        ("dobae", "도배 질문"): ("근거 도배 질문",),
        ("floor", "바닥 질문"): ("근거 바닥 질문",),
    }
    assert kb.cards is KB.cards


def test_same_search_query_is_sent_once(monkeypatch):
    calls = []

    async def lookup(query):
        calls.append(query)
        await asyncio.sleep(0)
        return ("r1",)

    specialists(
        monkeypatch, dobae=(None, lambda t: "공통 검색어"), floor=(None, lambda t: "공통 검색어")
    )
    tasks = [task("도배 질문", "dobae"), task("바닥 질문", "floor")]
    kb = asyncio.run(turn._prepare_search(tasks, KB, lookup))

    assert calls == ["공통 검색어"]
    assert kb.vector_rids == {("dobae", "도배 질문"): ("r1",), ("floor", "바닥 질문"): ("r1",)}


def test_failed_search_empties_only_its_query(monkeypatch, caplog):
    async def lookup(query):
        if "도배" in query:
            raise RuntimeError("연결 끊김")
        return ("r2",)

    specialists(monkeypatch, dobae=(None, lambda t: t), floor=(None, lambda t: t))
    tasks = [task("도배 질문 010-1234-5678", "dobae"), task("바닥 질문", "floor")]
    with caplog.at_level(logging.WARNING, logger=turn.__name__):
        kb = asyncio.run(turn._prepare_search(tasks, KB, lookup))

    assert kb.vector_rids[("floor", "바닥 질문")] == ("r2",)
    assert next(v for (code, _), v in kb.vector_rids.items() if code == "dobae") == ()
    assert "RuntimeError" in caplog.text
    assert "도배 질문" not in caplog.text and "1234" not in caplog.text  # 로그에 고객 글 없음


def test_failed_interpretation_stays_with_its_trade(monkeypatch, caplog):
    async def ok(text, *, context=""):
        return "해석"

    async def llm_down(text, *, context=""):
        raise llm.LLMError("시간 초과")

    async def broken(text, *, context=""):
        raise KeyError("칸")

    specialists(monkeypatch, dobae=(ok, None), floor=(llm_down, None), tile=(broken, None))
    tasks = [task("도배 질문", "dobae"), task("바닥 질문", "floor"), task("타일 질문", "tile")]
    with caplog.at_level(logging.WARNING, logger=turn.__name__):
        kb = asyncio.run(turn._interpret(tasks, KB, "", None, before_split={}))

    assert kb.interpretations == {
        ("dobae", "도배 질문"): "해석",
        ("floor", "바닥 질문"): None,
        ("tile", "타일 질문"): None,
    }
    assert "KeyError" in caplog.text and "LLMError" not in caplog.text


def test_same_trade_question_is_interpreted_once_with_latest_context(monkeypatch):
    calls = []

    async def interpret(text, *, context=""):
        calls.append((text, context))
        return context

    specialists(monkeypatch, dobae=(interpret, None))
    tasks = [
        task("같은 질문", "dobae", brief=("첫 사정",)),
        task("같은 질문", "dobae", brief=("둘째 사정",)),
    ]
    kb = asyncio.run(turn._interpret(tasks, KB, "", None, before_split={}))

    assert calls == [("같은 질문", "고객 사정: 둘째 사정")]
    assert kb.interpretations == {("dobae", "같은 질문"): "고객 사정: 둘째 사정"}


def test_seeded_and_split_interpretations_are_not_asked_again(monkeypatch):
    calls = []

    async def interpret(text, *, context=""):
        calls.append(text)
        return "새 해석"

    specialists(monkeypatch, dobae=(interpret, None), mokgong=(interpret, None))
    seeded = replace(KB, interpretations={("dobae", "도배 질문"): "앞서 읽음"})
    tasks = [task("도배 질문", "dobae"), task("목공 질문", "mokgong")]
    kb = asyncio.run(turn._interpret(tasks, seeded, "", None, before_split={"mokgong": None}))

    assert calls == []
    assert kb.interpretations == {
        ("dobae", "도배 질문"): "앞서 읽음",
        ("mokgong", "목공 질문"): None,
    }
