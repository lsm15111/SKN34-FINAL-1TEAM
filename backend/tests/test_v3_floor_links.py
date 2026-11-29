"""바닥 답을 실측 · 견적 설명 · 이 집 답 모양에 잇기. LLM 호출 없음."""

from test_v3_agent_turn import FACTS, KB, turn, words

from app.agent.v3 import agent_loop, house, quote_explain, templates
from app.agent.v3.answer import Part, Task
from app.agent.v3.schemas import Sentence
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


def test_house_state_turn_shows_floor_survey():
    a = turn("우리 집 마루 상태가 괜찮은지 봐 주세요").answer
    assert "실측 때 업체는 바닥 수평 · 들뜸" in words(a)


def test_survey_notice_counts_only_when_items_are_said():
    survey = floor_agent.with_survey(_survey_part()).sections[0].sentences[-1].text
    said = [Sentence(text="실측 때 업체가 확인해요.")]  # 집 상태 고지만 바꿔 쓴 글
    assert agent_loop.missing([survey], said) == [survey]
    listed = [Sentence(text="실측 때 바닥 수평과 습기를 업체가 봐요.")]
    assert agent_loop.missing([survey], listed) == []


def _survey_part():
    p = Part(route="trade", trade="floor")
    p.add(templates.section([templates.MY_HOUSE], route="trade", trade="floor"), "")
    return p


def test_floor_quote_card_comes_after_answer_once():
    for q in ("실측 견적서 비교하는데 마루 견적에 본드값이 따로 들어가요?",
              "실측 견적서 두 곳 비교, 기존 마루 철거비는 왜 집마다 달라요?"):  # fmt: skip
        task = Task(text=q, route="quote_explanation", trades=["floor"], policy=[], ctx=None,
                    facts=FACTS)  # fmt: skip
        part = quote_explain.run(task, KB)
        assert part.sections[0].sentences[0].text == templates.QUOTE_COMPARE  # 본답이 먼저
        assert sum("floor.price.quote-check" in c for c in part.used_cards) == 1


def test_floor_vendor_line_josa_is_clean():
    line = house._vendor("바닥에 단차가 있어요", None, floor=True)[0]
    assert line.startswith("높이 차이가 왜 그런지") and "(" not in line


def test_floor_vendor_lines_do_not_use_wallpaper_words_or_preventive_questions():
    line = house._vendor("책상 의자 부분 장판바닥이 울어요", None, floor=True)[0]
    assert line.startswith("바닥재가 운 곳") and "벽지" not in line
    # 아직 생기지 않은 일을 묻는 질문에는 원인 확인 부탁을 붙이지 않아요
    assert house._vendor("강마루에 러그 깔면 썩어요?", None, floor=True) == ()
    assert house._vendor("강화마루 오래 되면 냄새나나요?", None, floor=True) == ()
    # 이미 생긴 일이면 붙여요
    assert house._vendor("러그를 깔았더니 바닥이 썩었어요", None, floor=True)
    for q in (
        "보일러를 틀면 마루가 들떠요",
        "난방하면 마루가 벌어져요",
        "장판 밑 곰팡이가 심해요",
        "마루가 벌어지는데 어떻게 하면 돼요?",
        "장판이 울어요 이대로 둬도 돼요?",
        "환기해도 곰팡이가 계속 생겨요",
        "매트를 오래 깔아서 곰팡이가 피었는데 냄새나나요?",
    ):
        assert house._vendor(q, None, floor=True), q
