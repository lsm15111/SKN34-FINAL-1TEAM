"""바닥 답을 실측 · 견적 설명 · 이 집 답 모양에 잇기. LLM 호출 없음."""

from test_v3_agent_turn import FACTS, KB

from app.agent.v3 import house, quote_explain, templates
from app.agent.v3.answer import Part, Task
from app.agent.v3.specialists.floor import agent as floor_agent


def _texts(part):
    return [x.text for s in part.sections for x in s.sentences]


def test_house_state_notice_lists_floor_survey():
    p = Part(route="trade", trade="floor")
    p.add(templates.section([templates.MY_HOUSE], route="trade", trade="floor"), "")
    got = _texts(floor_agent.with_survey(p))
    assert got[-1].startswith("실측 때 업체는 바닥 수평 · 들뜸") and got[-1].endswith("봐요.")
    other = Part(route="trade", trade="floor")
    other.add(templates.section(["다른 고지예요."], route="trade", trade="floor"), "")
    assert _texts(floor_agent.with_survey(other)) == ["다른 고지예요."]


def test_vendor_quote_compare_adds_floor_check_card():
    task = Task(text="마루 실측 견적서 두 곳 비교는 어떻게 봐요?", route="quote_explanation",
                trades=["floor"], policy=[], ctx=None, facts=FACTS)  # fmt: skip
    part = quote_explain.run(task, KB)
    assert "floor.price.quote-check" in " ".join(part.used_cards)
    dobae = Task(text="실측 견적서 두 곳 비교는 어떻게 봐요?", route="quote_explanation",
                 trades=["dobae"], policy=[], ctx=None, facts=FACTS)  # fmt: skip
    assert not any("floor" in c for c in quote_explain.run(dobae, KB).used_cards)


def test_house_vendor_lines_use_floor_words():
    bad = house._vendor("마루가 군데군데 들떴어요", None, floor=True)
    assert bad[0].startswith("바닥 들뜸이 왜 그런지")
    work = house._vendor("셀프 레벨링이 필요할까요?", None, floor=True)
    assert "우리 집에 레벨링이 필요한지" in work[0] and "바닥 사진" in work[0]
    assert house._vendor("벽지가 들떠 있어요", None)[0].startswith("벽지 들뜸")  # 도배는 그대로
    assert house._vendor("기존 마루 철거까지 하면 기간이 얼마나 늘어요?", None, floor=True) == ()
