"""바닥 답을 실측 · 견적 설명 · 이 집 답 모양에 잇기. LLM 호출 없음."""

from app.agent.v3 import templates
from app.agent.v3.answer import Part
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
