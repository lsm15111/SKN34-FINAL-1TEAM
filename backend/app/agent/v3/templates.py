"""정해 둔 글 (LLM 미사용 · LLM 모드 공통). 해요체, 숫자 자리는 계산 엔진 결과로만 채운다.

여기 글에 든 고정 숫자(1372 소비자상담센터)는 출력 검사 허용 글(ALLOWED)에 넣는다.
화면 글 점검(UI/UX 글 담당)이 이 파일을 읽고 고칠 글을 낸다.
"""

from datetime import date

from app.agent.v3.schemas import Choice, Section, Sentence

WEEK = "월화수목금토일"
ALLOWED = "1372 소비자상담센터"


def s(text: str, cites: list[str] | None = None) -> Sentence:
    return Sentence(text=text, cites=cites or [])


def josa(word: str, with_final: str, without: str) -> str:
    """받침 있으면 with_final(이 · 은), 없으면 without(가 · 는). 한글로 안 끝나면 '이(가)'처럼 둘 다."""
    ch = (word or " ")[-1]
    if "가" <= ch <= "힣":
        return word + (with_final if (ord(ch) - 0xAC00) % 28 else without)
    return f"{word}{with_final}({without})"


def md(d: date) -> str:
    """12.15(화) 꼴 (copy-01 날짜 표기)."""
    return f"{d.month}.{d.day}({WEEK[d.weekday()]})"


def won(n: int) -> str:
    """문장 속 금액 표기(화면의 won과 같은 꼴). 값은 바꾸지 않고 모양만: 4609000 → '460만 9,000원'."""
    man, rest = divmod(n, 10_000)
    if not man:
        return f"{rest:,}원"
    return f"{man:,}만 {rest:,}원" if rest else f"{man:,}만 원"


def section(lines: list[str], *, title: str = "", route="guide", trade=None, source="template"):
    return Section(
        title=title, sentences=[s(x) for x in lines], source=source, route=route, trade=trade
    )


# ---- 범위 밖 ----
# 되받기 {w}에는 turn.OFF_KINDS 꼴에 맞은 낱말만 넣는다(고객 글을 그대로 옮기지 않게)
OFF_SAYS = {
    "food": ("오, {w_igun}!", "아쉽지만 먹는 건 제가 못 챙겨 드려요. 저는 집 공사만 챙겨요."),
    "news": ("{w_eul} 물으셨군요!", "그런 소식은 제가 찾아보지 못해요. 저는 집 공사만 챙겨요."),
    "play": (
        "{w_i} 생각나셨군요!",
        "아쉽지만 그런 이야기는 제가 잘 몰라요. 저는 집 공사만 챙겨요.",
    ),
    "money": ("{w_i} 궁금하셨군요!", "투자 · 대출 같은 돈 이야기는 제가 권해 드릴 수 없어요."),
    "move": ("{w}도 챙기시는군요!", "아쉽지만 그 일은 제가 못 해요. 저는 집 공사만 챙겨요."),
    "goods": ("{w} 고민이군요!", "가구 · 가전 일은 제가 잘 몰라요. 저는 집 공사만 챙겨요."),
    "learn": (
        "직접 배워 보시려는군요!",
        "배우는 곳은 제가 알려 드리기 어려워요. 저는 집 공사만 챙겨요.",
    ),
    "pay": ("", "결제 · 송금은 제가 대신 못 해요. 공사 대금은 업체와 직접 주고받아요."),
}
OUT = {
    "service": "아쉽지만 그 일은 제가 못 해요. 저는 집 공사만 챙겨요.",
    # 공사 낱말이 든 부탁: '집 공사만 챙겨요'라고 하면 어긋나요
    "work": "그 부탁은 제가 바로 들어 드리기 어려워요. 궁금한 걸 조금만 바꿔 적어 주시면 다시 찾아볼게요.",
    "vendor": "업체 한 곳을 콕 집어 권하진 않아요. 단가를 확인한 업체는 업체 보기에서 견줘 볼 수 있어요.",
    "legal": "법률 판단이나 대신 대응은 제가 해 드릴 수 없어요. 다툼이 생기면 1372 소비자상담센터에 물어볼 수 있어요.",
    "refund": "환불이 되는지는 계약서에 적힌 조건에 따라 달라요. 업체와 합의가 어려우면 1372 소비자상담센터에 물어볼 수 있어요.",
    "calc": "{ko} 금액은 집을 본 뒤 업체가 견적서로 알려 줘요. 제가 바로 계산해 드리는 건 도배 · 목공 · 바닥(강마루 · 장판)이에요.",
    # 바닥 견적 부탁(아래 단추를 누르면 바닥 담당이 답함)
    "calc_floor": "{names} 금액은 바로 계산해 드릴 수 있어요. 아래를 누르시면 이 집 기준으로 보여 드릴게요.",
}
# 지금 할 일 한 줄(단계별, NEXT 단추와 같은 열쇠)
NOW = {
    "info": "지금은 기본 정보를 넣을 차례예요.",
    "standard": "지금은 표준견적서를 보고 업체를 고를 차례예요.",
    "vendors": "지금은 업체를 골라 실측을 요청할 차례예요.",
    "visit": "지금은 실측 날짜를 챙길 차례예요.",
    "after_visit": "지금은 받은 실측 견적서를 견줘 볼 차례예요.",
    "construction": "지금은 공사 날짜를 챙길 차례예요.",
    "done": "공사 이야기라면 언제든 편하게 물어봐 주세요.",
}
NOW_NO_PROJECT = "기본 정보를 넣으시면 표준견적서부터 바로 볼 수 있어요."

# ---- 사람 말 ----
NOTE_AFTER = "궁금한 걸 물어보시면 그 사정에 맞춰 답해 드릴게요."
SOCIAL = {
    "greet": "안녕하세요, 재재예요! 공사하면서 궁금한 건 편하게 물어봐 주세요.",
    "thanks": "도움이 됐다니 다행이에요! 또 궁금한 게 생기면 편하게 말씀해 주세요.",
    "ok": "네, 알겠어요. 더 궁금한 게 있으면 말씀해 주세요.",
    # 사람이 아니라는 건 숨기지 않는다
    "about": "저는 믿집 상담 비서 재재예요. 사람 상담원은 아니지만 공사 순서 · 자재 · 관리법을 알려 드리고, "
    "표준견적서와 실측 일정도 같이 챙겨 드려요. 업체를 정하고 날짜를 확정하는 건 직접 눌러 주세요.",
    "human": "사람 상담원 연결은 제가 해 드릴 수 없어요. 공사 이야기는 업체 채팅에서 업체에 바로 물어볼 수 있고, "
    "다툼이 생기면 1372 소비자상담센터에 물어볼 수 있어요.",
    "complaint": "도움이 못 돼서 죄송해요. 궁금하신 걸 한 번만 더 적어 주시면 그것부터 바로 답해 드릴게요.",
    "upset": "많이 속상하셨겠어요. 무슨 일이 있었는지 적어 주시면 지금 할 수 있는 것부터 알려 드릴게요.",
    "do_for_me": "아쉽지만 연락 · 신고 · 예약 · 결제 · 서류 쓰기는 제가 대신 못 해요. 업체에 할 말은 사진과 날짜를 붙여 "
    "업체 채팅에 남겨 두시면 기록도 남아요. 합의가 어려우면 1372 소비자상담센터에 물어볼 수 있어요.",
    # 사정만 말함. 적어 둔 줄이 있으면 MEMO_KEEP · 그 줄 · NOTE_AFTER로 답한다
    "note": f"네, 알겠어요. {NOTE_AFTER}",
    # 기억하냐는 물음. 적어 둔 줄이 있으면 RECALL과 그 줄로 답한다
    "recall": "아직 적어 둔 사정이 없어요. 예산 · 식구 · 반려동물처럼 공사에 닿는 걸 말씀해 주시면 기억해 둘게요.",
}
MEMO_KEEP = "말씀하신 건 기억해 둘게요."
RECALL = "네, 기억하고 있어요."
BUDGET_COMPARE = "지금 표준견적서 합계와 견줘 보세요. 실제 금액은 실측 뒤 업체 견적서로 정해져요."

# ---- 정책 ----
# 표준견적서 계산 기준마다 설명이 다르다(StandardFacts.basis). 실제로 쓴 기준만 말한다
PRICE_DEEP = {
    "market": "업체 견적서에서 가장 흔한 단가(시장 단가)로 이 집 조건에 맞춰 계산한 금액이에요. "
    "실제 금액은 실측 뒤 업체 견적서로 정해져요.",
    "public": "공공 기준 단가로 이 집 조건에 맞춰 계산한 금액이에요. 실제 금액은 실측 뒤 업체 견적서로 정해져요.",
}
PRICE_DEEP_NO_PROJECT = "기본 정보를 넣어 주시면 이 집 조건으로 표준견적서를 바로 계산해 드릴게요."
PRICE_KNOWLEDGE = (
    "{ko} 금액은 집을 본 뒤 업체가 견적서로 알려 줘요. "
    "제가 바로 계산해 드리는 건 도배 · 목공 · 바닥(강마루 · 장판)이에요."
)
PERIOD_PLAN = "공사는 {plan}에서 {when}, 일하는 날로 {days}일이에요."
PERIOD_NO_PROJECT = "기본 정보를 넣어 주시면 예상 공정표로 공사 날짜를 바로 잡아 드릴게요."
PERIOD_KNOWLEDGE = (
    "{ko} 공사 기간은 집을 본 뒤 업체가 정해요. 실측 때 며칠 걸리는지 같이 물어보시면 좋아요."
)
# {plan} 예상 · 확정 공정표, {when} '1.22(금)~1.26(화)'
PLAN_TRADE = "{ko_eun} {plan}에서 {when}에 해요."
PLAN_TRADE_DAYS = "일하는 날로 {days}일이에요."
PLAN_NO_TRADE = "우리 집 공정표에는 {ko} 공사가 없어요."
# {order} '목공 → 마루 → 도배'
PLAN_ORDER = "우리 집 {plan}는 {order} 순서로 잡혀 있어요."
VENDOR_RECO = "업체 한 곳을 콕 집어 권하진 않아요. 대신 고를 때 볼 것을 알려 드릴게요."
BRAND_RECO = "제품 · 브랜드를 콕 집어 권하진 않아요. 대신 고르는 기준을 알려 드릴게요."
# 뒤에 기준 카드가 붙지 않으면(답이 모름) '알려 드릴게요'를 뺀 글로 바꿔요
RECO_SHORT = {
    VENDOR_RECO: "업체 한 곳을 콕 집어 권하진 않아요.",
    BRAND_RECO: "제품 · 브랜드를 콕 집어 권하진 않아요.",
}
DEFECT = (
    "하자인지는 제가 판정할 수 없어요. 사진과 날짜를 남겨 두고 업체에 먼저 알려 주세요. "
    "합의가 어려우면 1372 소비자상담센터에 물어볼 수 있어요."
)
DIY_RISKY = "{ko} 일 중 전기 · 가스 · 구조 · 방수에 닿는 일은 전문 업체에 맡기는 게 안전해요."
MY_HOUSE = "집 상태는 직접 봐야 정확히 알 수 있어요. 실측 때 업체가 확인해요."
UNKNOWN = "그건 제가 확실하게는 모르겠어요."
SAFETY_AFTER = "공사 질문은 안전을 확인한 뒤에 다시 물어봐 주세요."  # 위험 안내만 답할 때 끝 줄
UNKNOWN_WHERE = "{where}에 물어보시면 정확해요."
ASK_BACK = "어떤 걸 물어보신 건지 골라 주세요."

# ---- 앱이 하는 일(apps): 업체 목록 · 골라 주기. 금액은 카드에만 ----
# {ko} 공정 이름, {ko_eul} '도배를', {labels} 기준 3가지, {n} 고른 수, {left} 남은 자리
APP = {
    "no_project": "업체는 공사를 시작하면 이 집 지역에 맞춰 보여 드려요.",
    "not_in": "이 공사에는 {ko} 공정이 없어요.",
    "which_list": "어느 공정 업체를 볼까요?",
    "which_pick": "어느 공정 업체를 골라 드릴까요?",
    "failed": "업체 목록을 읽지 못했어요. 업체 칸에서 직접 볼 수 있어요.",
    "none": "가견적을 낸 {ko} 업체가 아직 없어요.",
    "list": "{ko} 업체예요. 담은 곳 먼저, 그다음 가견적이 낮은 곳부터 보여 드려요.",
    "list_by": "{ko} 업체를 {order}으로 보여 드려요.",
    "reply_note": "답이 빠른 순은 실측 요청에 답하기까지 걸린 시간으로 셌어요. 공사를 빨리 시작할 수 있는 차례는 아직 없어요.",
    "area_none": "{area} 업체는 없어서 이 집이 있는 {here} 업체를 보여 드려요.",
    "full": "{ko} 업체는 이미 3곳을 담았어요. 바꾸려면 담은 곳을 빼고 다시 골라 주세요.",
    "no_pick": "가견적을 낸 {ko} 업체는 모두 담았어요.",
    "pick": "{ko} 업체에서 볼 3가지({labels})를 많이 맞춘 곳부터, 같으면 가견적이 낮은 곳부터 골랐어요.",
    "pick_left": "담을 자리가 {left}곳 남아서 {n}곳만 골랐어요.",
    "pick_ask": "이 {n}곳을 담을까요? 담기만 하고, 실측 요청은 따로 눌러야 보내져요.",
}
APP_ALL = "{ko} 업체 모두 보기"
APP_DETAIL = "{name} 자세히"
ASK_AGAIN = "어느 쪽으로 하실지 하나만 골라 주세요."
EXTRACT_LEAD = "찾아보니 이렇게 나와 있어요."
EXTRACT_SUMMARY_LEAD = "찾아보니 이래요."
PART_FAILED = "나머지는 제가 확실하게는 모르겠어요."
# 여러 공종 중 못 찾은 공종을 한 줄로
PART_FAILED_WHICH = "{which} 쪽은 제가 확실하게는 모르겠어요."
SLOT_LEAD = "답을 더 맞추려면 하나만 알려 주세요."

# ---- 견적 설명: 표준견적서 줄 상태 6종 ----
LINE_STATE = {
    "included": "{name} 줄은 합계에 들어가요.",
    "bundled": "{name_eun} 다른 줄에 묶여 들어가서 따로 금액을 적지 않았어요.",
    "separate": "{name_eun} 따로 계산해서 합계에 더했어요.",
    "optional": "{name_eun} 고르면 더하는 줄이라 지금 합계에는 없어요.",
    "after_visit": "{name_eun} 집을 봐야 양을 알 수 있어서 실측 뒤 업체가 정해요. 괄호 금액은 참고 금액이에요.",
    "excluded": "{name_eun} 이번 공사에 넣지 않았어요.",
}
LINE_STATE_SPECIAL = {
    # 9판 C09 · D01 화면 글 그대로
    (
        "demolish",
        "after_visit",
    ): "뜯어낼 벽지 양은 집을 봐야 알 수 있어서 실측 뒤 업체가 정해요. 괄호 금액은 참고 금액이에요.",
}
STANDARD_IS = {
    "market": "표준견적서는 업체 견적서에서 가장 흔한 단가(시장 단가)로 계산한 금액이에요. "
    "실제 금액은 실측 뒤 업체 견적서로 정해져요.",
    "public": "표준견적서는 공공 기준 단가로 계산한 금액이에요. 실제 금액은 실측 뒤 업체 견적서로 정해져요.",
}
ESTIMATE_GAP = (
    "업체 가견적은 모두 표준견적서와 같은 수량으로 계산했어요. 차이는 업체가 확인한 단가에서 나요."
)
ESTIMATE_GAP_TOP = "{vendor} {lines} 단가가 다른 곳보다 높아요."
ESTIMATE_SEPARATE = "{vendor} {lines} 줄을 따로 받아요."
QUOTE_COMPARE = (
    "실측 견적서는 업체 양식 파일이라 줄끼리 견주지 않아요. "
    "무엇이 들어갔는지는 파일을 열거나 채팅으로 물어보세요."
)
TRADE_TOTAL = "우리 집 표준견적서의 {trade} 합계는 {total}이에요(부가세 포함)."
STANDARD_TOTAL = "공종을 모두 더한 우리 집 표준견적서 합계는 {total}이에요(부가세 포함)."
NOT_IN_ESTIMATE = "우리 집 표준견적서에는 {ko} 공사가 없어요."
NO_STANDARD = "아직 표준견적서가 없어요. 기본 정보를 넣어 주시면 바로 계산해 드릴게요."

# ---- 일정 ----
PLAN_READ = "예상 공정표는 이렇게 잡혔어요."
PLAN_NONE = "아직 공정표가 없어요. 기본 정보를 넣어 주시면 예상 공정표를 바로 잡아 드릴게요."
DRAFT_BEFORE = "공사 시작 희망일에 맞춰 실측 희망 기간을 잡아 봤어요."
DRAFT_NO_WISH = "공사 시작 희망일을 알려 주시면 실측 희망 기간을 잡아 드릴게요."
DRAFT_AFTER = "{vendor_ga} {range}에 된대요. 공사 시작 희망 {wish}에 맞추면 {day}이 무난해요."
DRAFT_RULE = "초안까지만 만들어 뒀어요. 보내기 · 날짜 확정은 직접 눌러 주세요."

# ---- 다음 할 일 버튼 (단계별) ----
NEXT: dict[str, list[Choice]] = {
    "info": [Choice(text="기본 정보 넣기", action="start")],
    "standard": [
        Choice(text="표준견적서 보기", action="standard"),
        Choice(text="업체 보기", action="vendors"),
    ],
    "vendors": [
        Choice(text="업체 보기", action="vendors"),
        Choice(text="실측 일정 잡기", action="visits_new"),
    ],
    "visit": [Choice(text="실측 일정 보기", action="visits")],
    "after_visit": [Choice(text="실측 견적서 비교", action="quotes")],
    "construction": [Choice(text="공정표 보기", action="plan")],
    "done": [Choice(text="공정표 보기", action="plan")],
}
NO_PROJECT_NEXT = [
    Choice(text="기본 정보 넣기", action="start"),
    Choice(text="표준견적서 보기", action="standard"),
]
