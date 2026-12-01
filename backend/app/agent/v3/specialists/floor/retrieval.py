"""바닥 상담에 쓰는 키워드 검색(바닥 공종 무게)과 답 카드 찾기."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.knowledge import bm25, cards, search3

if TYPE_CHECKING:
    from app.agent.v3.answer import KB
    from app.knowledge.bm25 import Result

K = 8  # 검색 자리
CARDS = 2  # 같이 보일 답 카드 수
ASKED_W = 0.7  # LLM 검색어(1)에 견준 고객 말 순위의 무게
CARD_MIN = 0.3  # 카드 열쇠 질문과의 점수. 쓸지는 LLM이 고르므로 바로 답하는 기준(0.55)보다 낮아요


def retrieve(kb: KB, question: str) -> Result:
    return search3.search(kb.ix, question, trades=["floor"], tags=kb.tags, k=K, synonyms=False)


def search(kb: KB, query: str, asked: str) -> Result:
    """담당 검색. LLM 검색어와 고객 말로 찾은 순위를 합치고(RRF), 출처 제한(법 · 안전 · 금액)은 고객 말로 본다.

    고객 말로도 찾은 글을 앞으로 올려요(LLM 검색어에서 빠진 낱말 채우기)."""
    from app.agent.v3.agent_desk import WIDE, own_first  # 공종 폴더를 먼저 읽어 늦게 불러요

    def find(q: str) -> Result:
        return search3.search(
            kb.ix, q, trades=["floor"], tags=kb.tags, k=WIDE, policy_text=asked, synonyms=False
        )

    res = find(query)
    score: dict[str, float] = {}
    hits: dict[str, bm25.Hit] = {}
    for found, w in ((res, 1.0), (find(asked), ASKED_W)):
        for i, h in enumerate(found.hits):
            hits.setdefault(h.ref, h)
            score[h.ref] = score.get(h.ref, 0.0) + w / (bm25.CONF["rrf_k"] + i + 1)
    best = sorted(hits.values(), key=lambda h: -score[h.ref])[:WIDE]
    return own_first(kb, bm25.Result(best, res.enough, res.policy), ("floor",))


def find_cards(kb: KB, question: str, refs: list[str], asked: str = "") -> list[cards.AnswerCard]:
    """바닥 · 공통 카드 중 열쇠 질문이 가까운 것. 검색 위 글을 인용한 카드는 점수를 조금 낮게 받아도 넣어요."""
    found = cards.find(kb.cards, question, trades=["floor"], k=4)
    seen = {m.card.id for m in found}
    idx = [
        i
        for r in refs[:5]
        for i in kb.cards.by_cite.get(r, [])
        if kb.cards.cards[i].trade in ("floor", "common") and kb.cards.cards[i].id not in seen
    ]
    found += cards.score(kb.cards, question, list(dict.fromkeys(idx)))
    cited = {kb.cards.cards[i].id for r in refs[:5] for i in kb.cards.by_cite.get(r, [])}
    ok = [(m.score + (0.1 if m.card.id in cited else 0.0), m.card) for m in found]
    ok = sorted((x for x in ok if x[0] >= CARD_MIN), key=lambda x: -x[0])
    _, banned = bm25.policy_of(asked or question)

    def allowed(c: cards.AnswerCard) -> bool:
        return not any(r in kb.ix.by_ref and kb.ix.by_ref[r].doc.kind in banned for r in c.cites())

    return [c for _, c in ok if allowed(c)][:CARDS]
