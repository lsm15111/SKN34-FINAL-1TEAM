"""바닥 상담에 쓰는 키워드 검색(바닥 공종 무게)과 답 카드 찾기."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.knowledge import cards, search3

if TYPE_CHECKING:
    from app.agent.v3.answer import KB
    from app.knowledge.bm25 import Result

K = 8  # 검색 자리
CARDS = 2  # 같이 보일 답 카드 수
CARD_MIN = 0.3  # 카드 열쇠 질문과의 점수. 쓸지는 LLM이 고르므로 바로 답하는 기준(0.55)보다 낮아요


def retrieve(kb: KB, question: str) -> Result:
    return search3.search(kb.ix, question, trades=["floor"], tags=kb.tags, k=K)


def find_cards(kb: KB, question: str, refs: list[str]) -> list[cards.AnswerCard]:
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
    return [c for _, c in ok[:CARDS]]
