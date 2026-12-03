"""내 공사 바꾸기: 고객 말에서 바꿀 칸을 정해 둔 꼴로 읽고, 바꾸기 전후 확인 카드를 만든다.

- 에이전트는 DB에 쓰지 않는다. 고객이 카드의 [적용하기]를 눌러야 chat.service가 project.service로 바꾼다.
- 면적 숫자는 고객 말에서만 읽고 평 → ㎡는 계산 엔진(calc.common.pyeong_to_m2)이 센다. 지금 값은 서버가 넘긴 facts만 본다.
- 단추 값은 '바꿀 것;바꿀 것@공사 rev'. 적용할 때 서버가 다시 검사하고, 그사이 공사가 바뀌었으면 바꾸지 않는다.
- 채팅으로 바꾸는 것: 면적(㎡ · 기준), 도배 · 바닥 · 목공 더하기 · 빼기, 벽지 · 바닥재 바꾸기, 목공 할 곳 더하기.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from app.agent.v3 import templates
from app.agent.v3.answer import Part
from app.agent.v3.schemas import Choice, CompareTable, ProjectFacts, TableRow, UiCard
from app.agent.v3.trades import BY_CODE, TRADE_CODES
from app.calc.common import pyeong_to_m2

KIND = "change_project"
APPLY, CANCEL = "app.apply", "app.cancel"  # 확인 카드 단추(chat.service가 받는다)
OPEN = ("dobae", "floor", "mokgong")  # 채팅으로 더하고 빼는 공정. 타일은 준비 중
GRADE = {"basic": "실크", "economy": "합지"}
FLOOR = {"maru": "강마루", "deco": "데코타일"}
MOK = {"molding": "몰딩", "base": "걸레받이", "door": "방문", "flatten": "벽 평탄화"}
BASIS = {"supply": "공급", "exclusive": "전용"}
PICK_NAME = {"dobae": "벽지", "floor": "바닥재"}
OPTIONS = {"dobae": GRADE, "floor": FLOOR}
MIN_M2, MAX_M2 = Decimal(10), Decimal(400)  # 기본 정보 칸과 같은 범위(둘 다 넘지 않음)
MAX_STEPS = 4
VALUE_MAX = 200

PYEONG = re.compile(
    r"(\d{1,3}(?:\.\d)?)\s*평(?!\s*당)|평수\s*(?:를|을|는|은)?\s*(\d{1,3}(?:\.\d)?)"
)
SQM = re.compile(r"(\d{2,3}(?:\.\d)?)\s*(?:㎡|m2|m²|제곱\s*미터|평방\s*미터)", re.IGNORECASE)
DROP = re.compile(r"빼|없애|안\s*할|안\s*해도|제외|취소")
GRADE_WORDS = (("basic", re.compile(r"실크")), ("economy", re.compile(r"합지")))
FLOOR_WORDS = (("deco", re.compile(r"데코\s*타일")), ("maru", re.compile(r"강마루")))
MOK_WORDS = (
    ("molding", re.compile(r"몰딩")),
    ("base", re.compile(r"걸레\s*받이")),
    ("door", re.compile(r"방\s*문|문\s*(?:교체|바꾸|새로)")),
    ("flatten", re.compile(r"평탄")),
)
NUM = re.compile(r"^\d{2,3}(?:\.\d)?$")
# 문맥 해석 없이 읽을 때: 바꾸라는 말이 있고 물음 · 설명 부탁이 아닐 때만 바꾸기로 본다
VERB = re.compile(r"바꿔|바꾸|바꿀|변경|수정|고쳐|추가|더해|더하|넣어|넣고|빼|없애|제외")
NOT_ORDER = re.compile(
    r"\?|얼마|어때|어떻|어떨|궁금|차이|까요|을까|할까|될까|나요|는지|을지|할지|하면|되면|되나|있나"
    r"|알려|설명|보여|추천|찾아|뭐|왜"
)
TO = re.compile(r"\s*(?:으로|로)")  # 'A에서 B로'면 B
QUOTED = re.compile(
    r"['\"‘’“”「」『』][^'\"‘’“”「」『』]*['\"‘’“”「」『』]"
)  # 따옴표 안은 값으로 읽지 않는다
NAME = re.compile(r"(?:이름|제목|명칭)(?:[^,.!?]*?(?:으로|로)(?!\w))?")  # 바꿀 이름까지
# 공간 · 벽 · 천장만 고르는 말('거실만', '천장은 빼고'). 채팅으로는 안 바꾼다
PART = re.compile(
    r"(?:(?:안방|작은\s*방|큰\s*방|방\s*(?:하나|한\s*개|한\s*칸|두\s*개)|방|거실|주방|부엌|천장|현관"
    r"|드레스\s*룸|베란다|발코니)\s*(?:만|은|는|빼고)|벽\s*만)(?!\w)"
)
# 앞에서 꺼낸 바꾸기를 그만두는 말
KEEP = re.compile(
    r"그대로\s*(?:둬|두|할|갈|유지|해)|원래대로|(?:바꾸|빼|없애|고치)지\s*(?:마|말|않)"
    r"|안\s*(?:바꿀|바꿔|바꾸|고칠)|(?:그거|그건|그것|이거|이건|아까|방금)\s*(?:거|것)?\s*취소"
    r"|관둘|관둬|없던\s*걸로"
)
OBJ = re.compile(r"\w(?:은|는|을|를|만|건|걸)\s*$")  # '방 하나는 빼고'처럼 뺄 것이 따로 있음


@dataclass(frozen=True)
class Wish:
    """고객 말에서 읽은 바꿀 것. 이 집 값과는 plan()이 견준다."""

    m2: Decimal | None = None
    pyeong: Decimal | None = None  # 평으로 말했으면 그 값(카드에 같이 보여요)
    basis: str = ""  # supply · exclusive · 빈 글(지금 기준)
    named: tuple[str, ...] = ()  # 고객 말에 든 공종
    drops: tuple[str, ...] = ()  # 그 공종 말 뒤에 '빼 · 없애 · 안 할'이 붙은 공종
    grade: str = ""
    floor: str = ""
    mokgong: tuple[str, ...] = ()
    name: bool = False  # 공사 이름을 바꾸려 함
    part: bool = False  # 공간 · 벽 · 천장만 고르려 함
    keep: bool = False  # 바꾸지 말라고 함


@dataclass(frozen=True)
class Step:
    kind: str  # area · add · drop
    trade: str = ""
    option: str = (
        ""  # add: 벽지(basic · economy) · 바닥재(maru · deco) · 목공 할 곳('molding+base')
    )
    m2: Decimal | None = None
    basis: str = ""

    def token(self) -> str:
        if self.kind == "area":
            return f"area:{self.m2}:{self.basis}"
        if self.kind == "add":
            return f"add:{self.trade}:{self.option}"
        return f"drop:{self.trade}"


def _target(found: list[re.Match], text: str) -> re.Match | None:
    """여러 번 나오면 '…로' 앞의 것, 없으면 마지막 것."""
    return next((m for m in found if TO.match(text, m.end())), found[-1] if found else None)


def _word(words, text: str) -> str:
    found = sorted(
        ((m, k) for k, rx in words for m in rx.finditer(text)), key=lambda x: x[0].start()
    )
    m = _target([x[0] for x in found], text)
    return next((k for x, k in found if x is m), "")


def _trades(text: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(말에 든 공종, 뺄 공종). 공종 말부터 다음 다른 공종 말 앞까지에 '빼 · 없애'가 있으면 뺄 공종."""
    found = [
        (m.start(), m.end(), c) for c in TRADE_CODES for m in BY_CODE[c].pattern.finditer(text)
    ]
    # '데코타일'의 '타일'처럼 다른 공종 낱말 안에 든 낱말은 그 공종이 아니에요(같은 자리면 타일을 뺌)
    spots = sorted(
        (s, c)
        for s, e, c in found
        if not any(
            k != c and s2 <= s and e <= e2 and ((s2, e2) != (s, e) or c == "tile")
            for s2, e2, k in found
        )
    )
    named = tuple(dict.fromkeys(c for _, c in spots))
    drops = []
    for i, (at, code) in enumerate(spots):
        end = next((x for x, c in spots[i + 1 :] if c != code), len(text))
        if DROP.search(text, at, end):
            drops.append(code)
    # '빼 줘, 마루'처럼 공종 말보다 앞에 온 말. '방 하나는 빼고'처럼 뺄 것이 따로 있으면 아님
    m = DROP.search(text)
    before = text[: m.start()] if m else ""
    if not drops and len(named) == 1 and m and m.start() < spots[0][0] and not OBJ.search(before):
        drops = list(named)
    return named, tuple(dict.fromkeys(drops))


def wish_of(text: str) -> Wish:
    text = QUOTED.sub(" ", text)
    name = NAME.search(text) is not None
    text = NAME.sub(" ", text)
    keep = KEEP.search(text) is not None and not VERB.search(KEEP.sub(" ", text))
    pyeong = m2 = None
    if m := _target(list(PYEONG.finditer(text)), text):
        pyeong = Decimal(m.group(1) or m.group(2))
        m2 = pyeong_to_m2(pyeong)
    elif m := _target(list(SQM.finditer(text)), text):
        m2 = Decimal(m.group(1))
    basis = "exclusive" if "전용" in text else "supply" if "공급" in text else ""
    named, drops = _trades(text)
    return Wish(
        m2=m2,
        pyeong=pyeong,
        basis=basis,
        named=named,
        drops=drops,
        grade=_word(GRADE_WORDS, text),
        floor=_word(FLOOR_WORDS, text),
        mokgong=tuple(k for k, rx in MOK_WORDS if rx.search(text)),
        name=name,
        part=PART.search(text) is not None,
        keep=keep,
    )


def asked(text: str) -> Wish | None:
    """문맥 해석 없이(LLM 미사용 · 해석 실패) 분명한 바꾸기 부탁만 읽는다. 물음 · 설명 부탁이면 None."""
    if NOT_ORDER.search(text):
        return None
    w = wish_of(text)
    if not (VERB.search(text) or w.keep):
        return None
    return w if w.m2 is not None or w.name or any(c in OPEN for c in w.named) else None


def value(steps: list[Step], rev: int) -> str:
    return ";".join(s.token() for s in steps) + f"@{rev}"


def _step(token: str) -> Step | None:
    kind, _, rest = token.partition(":")
    if kind == "area":
        num, _, basis = rest.partition(":")
        if not NUM.match(num) or basis not in BASIS or not MIN_M2 < Decimal(num) < MAX_M2:
            return None
        return Step("area", m2=Decimal(num), basis=basis)
    if kind == "drop":
        return Step("drop", rest) if rest in OPEN else None
    trade, _, option = rest.partition(":")
    if kind != "add" or trade not in OPEN:
        return None
    if trade == "mokgong":
        items = option.split("+")
        ok = items and all(x in MOK for x in items) and len(set(items)) == len(items)
    else:
        ok = option in OPTIONS[trade]
    return Step("add", trade, option) if ok else None


def parse(raw: str | None) -> tuple[list[Step], int] | None:
    """단추 값 → (바꿀 것, 카드를 만들 때 본 공사 rev). 정해 둔 꼴이 아니면 None."""
    body, sep, rev = (raw or "")[:VALUE_MAX].rpartition("@")
    if not sep or not rev.isdigit() or not body:
        return None
    tokens = body.split(";")
    steps = [_step(t) for t in tokens[: MAX_STEPS + 1]]
    if len(tokens) > MAX_STEPS or any(s is None for s in steps):
        return None
    keys = [s.trade or s.kind for s in steps if s is not None]
    if len(set(keys)) != len(keys):  # 같은 칸을 두 번 바꾸지 않아요
        return None
    return [s for s in steps if s is not None], int(rev)


def fields(steps: list[Step]) -> dict:
    """project.schemas.HomeChange 칸."""
    out: dict = {"drop": []}
    for s in steps:
        if s.kind == "area":
            out |= {"area_m2": s.m2, "area_basis": s.basis}
        elif s.kind == "drop":
            out["drop"].append(s.trade)
        elif s.trade == "mokgong":
            out["add_mokgong"] = s.option.split("+")
        else:
            out[f"add_{s.trade}"] = s.option
    return out


@dataclass
class Plan:
    steps: list[Step]
    rows: list[list[str]]  # 카드 표 줄(칸 이름, 지금, 바꾸면)
    lines: list[str]  # 못 바꾸는 까닭 · 더 말해 줄 것
    pick: str = ""  # 고객이 보기 하나를 골라야 하는 공정(dobae · floor)


def _ko(code: str) -> str:
    return BY_CODE[code].ko


def _area(m2: float | Decimal | None, basis: str | None) -> str:
    if m2 is None:
        return "—"
    return f"{Decimal(str(m2)):.1f}㎡ · {BASIS.get(basis or '', '기준 모름')}"


def plan(wish: Wish, trades: tuple[str, ...], f: ProjectFacts) -> Plan:
    """고객이 바라는 것을 이 집 값과 견줘 바꿀 것 · 카드 표 줄 · 못 하는 까닭으로 나눈다."""
    out = Plan([], [], [])
    if wish.name:
        out.lines.append(templates.CHANGE["name"])
    if wish.m2 is not None:
        basis = wish.basis or f.area_basis or "supply"
        if not MIN_M2 < wish.m2 < MAX_M2:
            out.lines.append(templates.CHANGE["area_range"])
        elif f.area_m2 is not None and Decimal(str(f.area_m2)) == wish.m2 and basis == f.area_basis:
            out.lines.append(templates.CHANGE["same_area"])
        else:
            out.steps.append(Step("area", m2=wish.m2, basis=basis))
            after = _area(wish.m2, basis) + (f"({wish.pyeong}평)" if wish.pyeong else "")
            out.rows.append(["면적", _area(f.area_m2, f.area_basis), after])
    now = list(f.trades)
    after = list(now)
    # 문맥 해석이 고른 공종 가운데 고객이 말로 꺼낸 것만(말에 없는 공종은 바꾸지 않아요)
    for code in [c for c in dict.fromkeys(trades or wish.named) if c in wish.named]:
        if code == "tile":
            out.lines.append(templates.CHANGE["tile"])
        elif code not in OPEN:
            out.lines.append(templates.CHANGE["other"].format(ko=_ko(code)))
        elif wish.part:
            if templates.CHANGE["part"] not in out.lines:
                out.lines.append(templates.CHANGE["part"])
        elif code in wish.drops:
            _drop(out, code, now, after)
        else:
            _add(out, code, wish, f, after)
    if after != now:
        out.rows.insert(
            1 if out.rows and out.rows[0][0] == "면적" else 0,
            ["공정", " · ".join(map(_ko, now)) or "—", " · ".join(map(_ko, after)) or "—"],
        )
    return out


def _drop(out: Plan, code: str, now: list[str], after: list[str]) -> None:
    if code not in now:
        out.lines.append(templates.CHANGE["not_in"].format(ko=_ko(code)))
    elif len([t for t in after if t in OPEN]) <= 1 and code in after:
        out.lines.append(templates.CHANGE["last"].format(ko=_ko(code)))
    else:
        after.remove(code)
        out.steps.append(Step("drop", code))


def _add(out: Plan, code: str, wish: Wish, f: ProjectFacts, after: list[str]) -> None:
    has = code in f.trades
    if code == "mokgong":
        new = [x for x in wish.mokgong if x not in f.mokgong_items]
        if not wish.mokgong and not has:
            out.lines.append(templates.CHANGE["mok_items"])
        elif not new:
            out.lines.append(
                templates.CHANGE["same" if wish.mokgong else "has"].format(ko=_ko(code))
            )
        else:
            items = [*f.mokgong_items, *new]
            out.steps.append(Step("add", code, "+".join(new)))
            before = " · ".join(MOK[x] for x in f.mokgong_items) or "—"
            out.rows.append(["목공 할 곳", before, " · ".join(MOK[x] for x in items)])
            if not has:
                after.append(code)
        return
    names = OPTIONS[code]
    now = (f.grade if code == "dobae" else f.floor_kind) or ""
    want = wish.grade if code == "dobae" else wish.floor
    if want and has and want == now:
        out.lines.append(templates.CHANGE["same"].format(ko=_ko(code)))
    elif want:
        out.steps.append(Step("add", code, want))
        out.rows.append([PICK_NAME[code], names.get(now, "—"), names[want]])
        if not has:
            after.append(code)
    elif has:
        out.lines.append(templates.CHANGE["has"].format(ko=_ko(code)))
    elif out.pick:  # 보기를 고를 칸은 한 번에 하나만
        out.lines.append(templates.CHANGE["say_pick"].format(ko=_ko(code)))
    else:
        out.pick = code
        out.rows.append([PICK_NAME[code], "—", " · ".join(names.values()) + " 중 고르기"])
        after.append(code)


def _why_not(f: ProjectFacts | None) -> str | None:
    if f is None:
        return templates.CHANGE["no_project"]
    if f.locked:
        return templates.CHANGE["locked"]
    if not f.home or f.rev is None:
        return templates.CHANGE["old"]
    return None


def answer(part: Part, wish: Wish, trades: tuple[str, ...], f: ProjectFacts | None) -> None:
    """확인 카드(바꾸기 전후 표 + [적용하기] · [취소]). 바꿀 것이 없으면 까닭만."""
    if wish.keep:
        _say(part, _keep_lines(wish, f))
        return
    why = _why_not(f)
    if why is not None or f is None:
        _say(part, [why or templates.CHANGE["no_project"]])
        return
    p = plan(wish, trades, f)
    if not p.steps and not p.pick:
        _say(part, p.lines or [templates.CHANGE["what"]])
        return
    rev = f.rev or 0
    if p.pick:
        apply = [
            Choice(
                text=f"{name}로 적용하기", route="guide", slot=APPLY,
                value=value([*p.steps, Step("add", p.pick, key)], rev),
            )
            for key, name in OPTIONS[p.pick].items()
        ]  # fmt: skip
        head = [templates.CHANGE["ask_pick"].format(name=PICK_NAME[p.pick])]
    else:
        apply = [Choice(text="적용하기", route="guide", slot=APPLY, value=value(p.steps, rev))]
        head = [templates.CHANGE["ask"]]
    card = UiCard(
        kind="confirm",
        title="내 공사 바꾸기",
        table=CompareTable(cols=["", "지금", "바꾸면"], rows=[TableRow(cells=r) for r in p.rows]),
        choices=[*apply, Choice(text="취소", route="guide", slot=CANCEL)],
    )
    _say(part, [*head, *p.lines, templates.CHANGE["after"]], card)


def _keep_lines(wish: Wish, f: ProjectFacts | None) -> list[str]:
    """바꾸지 말라는 말: 새 카드 없이 지금 값만."""
    out = [templates.CHANGE["keep"]]
    if f is not None and wish.m2 is not None and f.area_m2 is not None:
        out.append(f"면적: {_area(f.area_m2, f.area_basis)}")
    if f is not None and any(c in OPEN for c in wish.named) and f.trades:
        out.append(f"공정: {' · '.join(map(_ko, f.trades))}")
    return out


def _say(part: Part, lines: list[str], card: UiCard | None = None) -> None:
    part.add(templates.section(lines, title="[내 공사]", route="guide"), "\n".join(lines))
    if card is not None:
        part.cards.append(card)


def result(lines: list[str], *, done: bool = False) -> Part:
    """[적용하기] · [취소] 뒤 정해 둔 글. 바꿨으면 표준견적서 · 공정표로 가는 단추."""
    part = Part(route="guide")
    card = (
        UiCard(
            kind="next_step",
            choices=[
                Choice(text="표준견적서 보기", action="standard"),
                Choice(text="공정표 보기", action="plan"),
            ],
        )
        if done
        else None
    )
    _say(part, lines, card)
    return part


def done_lines(steps: list[Step]) -> list[str]:
    """[적용하기] 뒤 정해 둔 글: 바뀐 것만 한 줄씩."""
    out = [templates.CHANGE["applied"]]
    for s in steps:
        if s.kind == "area":
            out.append(f"면적: {_area(s.m2, s.basis)}")
        elif s.kind == "drop":
            out.append(f"뺀 공정: {_ko(s.trade)}")
        elif s.trade == "mokgong":
            out.append(f"더한 목공 할 곳: {' · '.join(MOK[x] for x in s.option.split('+'))}")
        else:
            out.append(f"{_ko(s.trade)} {PICK_NAME[s.trade]}: {OPTIONS[s.trade][s.option]}")
    return out
