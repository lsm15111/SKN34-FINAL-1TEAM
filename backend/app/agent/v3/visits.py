"""실측 요청 확인 카드: 고객 말에서 공정 · 업체 · 날짜 말 · 오전 오후를 정해 둔 꼴로 읽고, 다 있으면 확인 카드를 만든다.

- 에이전트는 DB에 쓰지 않는다. 고객이 [실측 요청 보내기]를 눌러야 chat.service가 실측 요청 서비스로 보낸다.
- 날짜 말은 고객 말에서만 읽고, 날짜는 계산 엔진(calc.visit_day)이 오늘 · 공휴일로 센다.
- 업체 · 빈 반나절은 chat 도구가 넘긴 VisitFacts(담은 업체, 업체 영업일의 빈 반나절)만 본다.
- 공정 · 업체 · 날짜가 비거나 여럿이면 칩으로 되묻고, 칩 값에 고른 것을 싣는다('업체 id|반나절|날짜 말').
- 확인 단추 값은 '공정:업체 id:날짜:반나절@공사 rev'. 보낼 때 서버가 다시 검사한다.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import date
from typing import Literal, get_args

from app.agent.v3 import templates
from app.agent.v3.answer import Part
from app.agent.v3.schemas import (
    Choice,
    CompareTable,
    ProjectFacts,
    TableRow,
    UiCard,
    VisitFacts,
    VisitTradeFact,
    VisitVendorFact,
)
from app.agent.v3.templates import VISIT, josa
from app.agent.v3.trades import BY_CODE
from app.calc import visit_day
from app.calc.slots import HALVES, Half
from app.calc.visit_day import Kind, When

KIND = "request_visit"
SLOT = f"app.{KIND}"  # 칩: 관문 · 문맥 해석 없이 이 길로 다시
SEND, CANCEL = "app.visit.send", "app.visit.cancel"  # 확인 카드 단추(chat.service가 받는다)
TRADES = ("dobae", "mokgong", "floor", "tile")  # 실측을 요청하는 공정
CHIPS = 4
VALUE_MAX = 200
HALF_KO = {"am": "오전", "pm": "오후"}
DAY_KO = "월화수목금토일"
OFFSET_KO = {0: "오늘", 1: "내일", 2: "모레", 3: "글피"}
WEEK_KO = {0: "이번 주 ", 1: "다음 주 ", 2: "다다음 주 "}
type VisitLookup = Callable[[], Awaitable[VisitFacts | None]]
type Result = Literal["sent", "failed", "cancelled"]

# 문맥 해석 없이 읽을 때: '실측'과 부탁하는 말이 있고 물음 · 설명 부탁 · 바꾸기 · 취소가 아닐 때만
VISIT_WORD = re.compile(r"실측")
ORDER = re.compile(r"요청|신청|잡아|잡고|예약|불러|부탁|와\s*(?:달|주)|오라고|보내|넣어")
NOT_ORDER = re.compile(
    r"\?|초안|어떻게|어떡|어때|어떨|뭐|왜|얼마|무료|비용|궁금|누가|누구|언제(?!든|라도)|까요|을까|할까|나요"
    r"|는지|을지|할지|하면|되면|되나|있나|알려|설명|보여|차이|비교|취소|바꾸|바꿔|변경|미뤄|미루|당겨"
)
ISO = re.compile(r"(20\d{2})\s*[-./]\s*(\d{1,2})\s*[-./]\s*(\d{1,2})")
MONTH_DAY = re.compile(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일")
DOT_DAY = re.compile(r"(?<![\d.])(\d{1,2})\s*[./]\s*(\d{1,2})(?![\d.]|\s*(?:평|㎡|m))")
DAY_ONLY = re.compile(r"(?<![\d.])(\d{1,2})\s*일(?!\s*(?:뒤|후|안|동안|간|째|정도|쯤|걸))")
OFFSET_N = re.compile(r"(\d{1,2})\s*(일|주)\s*(?:뒤|후)")
OFFSETS = (
    (3, re.compile(r"글피")),
    (2, re.compile(r"모레")),
    (1, re.compile(r"내일")),
    (0, re.compile(r"오늘")),
)
WEEKS = ((2, re.compile(r"다다음\s*주")), (1, re.compile(r"다음\s*주|담\s*주|차주")),
         (0, re.compile(r"이번\s*주|금주")))  # fmt: skip
WEEKDAY = re.compile(r"([월화수목금토일])\s*(?:요일|욜)")
WORKDAY = re.compile(r"평일|주중")
FIRST = re.compile(
    r"가장\s*빠른|제일\s*빠른|최대한\s*빨리|빠른\s*날|빨리|아무\s*때|아무\s*날|언제든|언제라도|상관\s*없"
)
AM = re.compile(r"오전|아침")
PM = re.compile(r"오후|점심\s*(?:뒤|후|지나)|저녁")
HOUR = re.compile(r"(\d{1,2})\s*시(?!간)")
# 업체 이름을 줄여 부를 때 떼는 끝말('한결인테리어' → '한결')
SUFFIX = re.compile(r"(?:인테리어|도배|목공|건설|디자인|시공|집수리|하우징)$")
AFTER = r"(?=$|[^가-힣]|에|한테|으로|로|은|는|이|가|을|를|도|랑|하고|쪽)"


@dataclass(frozen=True)
class Wish:
    """고객 말 · 칩에서 읽은 실측 요청. 날짜는 아직 말(When)이고 계산 엔진이 센다."""

    said: str = ""  # 업체 이름을 찾을 글(가린 고객 말)
    vendor: uuid.UUID | None = None  # 칩으로 고른 업체
    when: When | None = None
    half: Half | None = None


def _half(text: str) -> Half | None:
    am, pm = bool(AM.search(text)), bool(PM.search(text))
    if am != pm:
        return "am" if am else "pm"
    if am or not (m := HOUR.search(text)):
        return None
    h = int(m.group(1))
    return "am" if 7 <= h <= 11 else "pm" if 1 <= h <= 6 or 12 <= h <= 20 else None


def when_of(text: str) -> When | None:
    """고객 날짜 말을 꼴로(날짜는 세지 않는다). 날짜 말이 없으면 None."""
    if m := ISO.search(text):
        return When("date", year=int(m[1]), month=int(m[2]), day=int(m[3]))
    if m := MONTH_DAY.search(text) or DOT_DAY.search(text):
        return When("date", month=int(m[1]), day=int(m[2]))
    first, work = bool(FIRST.search(text)), bool(WORKDAY.search(text))
    for n, rx in OFFSETS:
        if rx.search(text):
            return When("offset", days=n)
    if m := OFFSET_N.search(text):
        return When("offset", days=int(m[1]) * (7 if m[2] == "주" else 1))
    if re.search(r"일주일\s*(?:뒤|후)", text):
        return When("offset", days=7)
    week = next((n for n, rx in WEEKS if rx.search(text)), None)
    if days := tuple(dict.fromkeys(DAY_KO.index(x) for x in WEEKDAY.findall(text))):
        return When("weekday", weekdays=days, week=week)
    if "주말" in text:
        return When("weekend", week=week, first=first)
    if week is not None:
        return When("week", week=week, workdays=work, first=first)
    if m := DAY_ONLY.search(text):
        return When("date", day=int(m[1]))
    if work or first:
        return When("any", workdays=work, first=first)
    return None


def wish_of(text: str, more: str = "") -> Wish:
    """날짜 말 · 반나절은 고객 말(text)에서만 읽는다. 업체 이름은 more(문맥 해석이 풀어 쓴 글)에서도 찾는다."""
    return Wish(said=" ".join(x for x in (text, more) if x), when=when_of(text), half=_half(text))


def asked(text: str) -> Wish | None:
    """문맥 해석 없이(LLM 미사용 · 해석 실패) 분명한 실측 요청 부탁만 읽는다. 물음 · 설명 부탁이면 None."""
    if not VISIT_WORD.search(text) or not ORDER.search(text) or NOT_ORDER.search(text):
        return None
    return wish_of(text)


def label(w: When) -> str:
    """한 날을 가리키는 상대 날짜 말의 이름('이번 주 토요일'). 날짜를 직접 말했거나 기간이면 빈 글."""
    if w.kind == "offset":
        return OFFSET_KO.get(w.days, f"{w.days}일 뒤")
    if w.kind == "weekday" and len(w.weekdays) == 1:
        week = WEEK_KO[w.week] if w.week is not None else ""
        return week + DAY_KO[w.weekdays[0]] + "요일"
    return ""


# ---- 칩 · 단추 값 ----
def _enc(w: When) -> str:
    flags = ("w" if w.workdays else "") + ("f" if w.first else "")
    week = "" if w.week is None else str(w.week)
    wds = "".join(map(str, w.weekdays))
    return f"{w.kind}:{w.days}:{w.year}:{w.month}:{w.day}:{wds}:{week}:{flags}"


def _dec(raw: str) -> When | None:
    parts = raw.split(":")
    if len(parts) != 8:
        return None
    kind, days, year, month, day, wds, week, flags = parts
    nums = (days, year, month, day)
    if kind not in get_args(Kind) or not all(x.isdigit() and len(x) <= 4 for x in nums):
        return None
    if not re.fullmatch(r"[0-6]{0,7}", wds) or len(set(wds)) != len(wds):
        return None
    if week not in ("", "0", "1", "2") or not re.fullmatch(r"w?f?", flags):
        return None
    return When(
        kind,  # type: ignore[arg-type]
        days=int(days), year=int(year), month=int(month), day=int(day),
        weekdays=tuple(int(c) for c in wds), week=None if week == "" else int(week),
        workdays="w" in flags, first="f" in flags,
    )  # fmt: skip


def chip_value(w: Wish) -> str:
    return f"{w.vendor or ''}|{w.half or ''}|{_enc(w.when) if w.when else ''}"


def from_value(raw: str | None) -> Wish:
    """칩 값 → 고른 것. 정해 둔 꼴이 아닌 칸은 비운다(처음부터 되묻는다)."""
    parts = (raw or "")[:VALUE_MAX].split("|")
    if len(parts) != 3:
        return Wish()
    vid, half, when = parts
    try:
        vendor = uuid.UUID(vid) if vid else None
    except ValueError:
        vendor = None
    return Wish(
        vendor=vendor if vendor is not None and str(vendor) == vid else None,
        when=_dec(when) if when else None,
        half=half if half in HALVES else None,  # type: ignore[arg-type]
    )


def value(trade: str, vendor: uuid.UUID, day: date, half: Half, rev: int) -> str:
    return f"{trade}:{vendor}:{day.isoformat()}:{half}@{rev}"


def parse(raw: str | None) -> tuple[str, uuid.UUID, date, Half, int] | None:
    """확인 단추 값 → (공정, 업체 id, 날짜, 반나절, 카드를 만들 때 본 공사 rev). 정해 둔 꼴이 아니면 None."""
    body, sep, rev = (raw or "")[:VALUE_MAX].rpartition("@")
    if not sep or not rev.isdigit() or len(rev) > 9:
        return None
    parts = body.split(":")
    if len(parts) != 4:
        return None
    trade, vid, day, half = parts
    if trade not in TRADES or half not in HALVES:
        return None
    try:
        vendor, d = uuid.UUID(vid), date.fromisoformat(day)
    except ValueError:
        return None
    if str(vendor) != vid or d.isoformat() != day:
        return None
    return trade, vendor, d, half, int(rev)  # type: ignore[return-value]


# ---- 글 ----
def day_text(d: date, today: date) -> str:
    """12.6(토). 올해가 아니면 2027.1.5(화)."""
    md = templates.md(d)
    return md if d.year == today.year else f"{d.year}.{md}"


def slot_text(d: date, half: str, today: date) -> str:
    return f"{day_text(d, today)} {HALF_KO[half]}"


def _ko(trade: str) -> str:
    return BY_CODE[trade].ko


def _say(part: Part, lines: list[str], card: UiCard | None = None) -> None:
    part.add(templates.section(lines, title="[실측]", route="guide"), "\n".join(lines))
    if card is not None:
        part.cards.append(card)


def _go(action: str, text: str, trade: str | None = None) -> UiCard:
    return UiCard(kind="next_step", choices=[Choice(text=text, action=action, trade=trade)])


def _chip(text: str, trade: str, w: Wish) -> Choice:
    return Choice(text=text, route="guide", trade=trade, slot=SLOT, value=chip_value(w))


def _slot_chips(trade: str, w: Wish, picks: list[tuple[str, date, Half]]) -> UiCard:
    return UiCard(
        kind="choices",
        choices=[
            _chip(
                text,
                trade,
                replace(w, half=h, when=When("date", year=d.year, month=d.month, day=d.day)),
            )
            for text, d, h in picks[:CHIPS]
        ],
    )


# ---- 답 ----
def _flat(x: str) -> str:
    return re.sub(r"\s+", "", x)


def _named(said: str, vf: VisitFacts) -> list[tuple[VisitTradeFact, VisitVendorFact]]:
    """고객 말에 이름이 든 담은 업체. 없으면 끝말을 뗀 이름('한결인테리어' → '한결')이 낱말로 든 업체."""
    every = [(t, v) for t in vf.trades for v in t.vendors]
    flat = _flat(said)
    full = [(t, v) for t, v in every if _flat(v.name) and _flat(v.name) in flat]
    if full:  # '한결도배'를 말하면 '결도배'도 들어 있지만 긴 이름만
        names = {_flat(v.name) for _, v in full}
        return [
            (t, v)
            for t, v in full
            if not any(n != _flat(v.name) and _flat(v.name) in n for n in names)
        ]
    out = []
    for t, v in every:
        stem = SUFFIX.sub("", _flat(v.name))
        if len(stem) >= 2 and re.search(rf"(?<![가-힣]){re.escape(stem)}{AFTER}", said):
            out.append((t, v))
    return out


def _pick_vendor(
    wish: Wish, trades: tuple[str, ...], vf: VisitFacts
) -> list[tuple[VisitTradeFact, VisitVendorFact]]:
    """고른 업체(칩 id) · 이름을 말한 업체. 여러 공정에 있으면 말한 공정으로 좁힌다."""
    every = [(t, v) for t in vf.trades for v in t.vendors]
    found = [(t, v) for t, v in every if v.vendor_id == wish.vendor] if wish.vendor else []
    found = found or _named(wish.said, vf)
    narrow = [(t, v) for t, v in found if t.trade in trades]
    return narrow or found


async def answer(
    part: Part,
    wish: Wish,
    trades: tuple[str, ...],
    f: ProjectFacts | None,
    load: VisitLookup | None,
    today: date | None,
) -> None:
    """공정 → 업체 → 날짜 → 반나절 차례로 빈 것을 칩으로 되묻고, 다 있으면 확인 카드. DB에는 쓰지 않는다."""
    if f is None or load is None:
        _say(part, [VISIT["no_project"]], _go("start", "기본 정보 넣기"))
        return
    vf = await load() if today is not None else None
    if vf is None or not vf.trades or today is None:
        _say(part, [VISIT["failed"]], _go("visits_new", "실측 일정 잡기"))
        return
    found = _pick_vendor(wish, trades, vf)
    if len(found) > 1:
        many = len({t.trade for t, _ in found}) > 1
        chips = [
            _chip(
                f"{v.name} · {_ko(t.trade)}" if many else v.name,
                t.trade,
                replace(wish, vendor=v.vendor_id),
            )
            for t, v in found
        ]
        _say(part, [VISIT["which_vendor"]], UiCard(kind="choices", choices=chips[:CHIPS]))
        return
    if found:
        tf, vendor = found[0]
    else:
        by = {t.trade: t for t in vf.trades}
        asked_ = [t for t in trades if t in BY_CODE]
        pool = [t for t in asked_ if t in by]
        if asked_ and not pool:
            _say(part, [VISIT["not_in"].format(ko=_ko(asked_[0]))])
            return
        pool = pool or list(by)
        if len(pool) > 1:
            chips = [_chip(f"{_ko(t)} 실측", t, wish) for t in pool]
            _say(part, [VISIT["which_trade"]], UiCard(kind="choices", choices=chips[:CHIPS]))
            return
        tf, vendor = by[pool[0]], None
    ko = _ko(tf.trade)
    if tf.chosen:
        _say(part, [VISIT["chosen"].format(ko=ko)], _go("visits", "실측 일정 보기"))
        return
    if vendor is None:
        ready = [v for v in tf.vendors if v.state == "ok"]
        if not tf.vendors:
            _say(
                part,
                [VISIT["no_shortlist"].format(ko=ko)],
                _go("vendors", f"{ko} 업체 보기", tf.trade),
            )
            return
        if not ready:
            key = "all_asked" if all(v.state == "asked" for v in tf.vendors) else "none_ready"
            _say(part, [VISIT[key].format(ko=ko)], _go("visits", "실측 일정 보기"))
            return
        if len(ready) > 1:
            chips = [_chip(v.name, tf.trade, replace(wish, vendor=v.vendor_id)) for v in ready]
            _say(part, [VISIT["which_vendor"]], UiCard(kind="choices", choices=chips[:CHIPS]))
            return
        vendor = ready[0]
    elif vendor.state == "asked":
        _say(part, [VISIT["already"].format(vendor=vendor.name)], _go("visits", "실측 일정 보기"))
        return
    elif vendor.state != "ok":
        _say(part, [VISIT["cannot"].format(vendor=vendor.name)])
        return
    _day(part, replace(wish, vendor=vendor.vendor_id), tf.trade, vendor, f, vf, today)


def _day(
    part: Part,
    wish: Wish,
    trade: str,
    v: VisitVendorFact,
    f: ProjectFacts,
    vf: VisitFacts,
    today: date,
) -> None:
    free, hol = v.free, vf.holidays
    eun = josa(v.name, "은", "는")
    if not free:
        _say(
            part,
            [VISIT["none_open"].format(vendor_eun=eun)],
            _go("vendors", f"{_ko(trade)} 업체 보기", trade),
        )
        return
    if wish.when is None:
        _quick(part, [VISIT["when"]], trade, wish, v, vf, today)
        return
    days = visit_day.days_of(wish.when, today, hol)
    ok = [d for d in days if visit_day.why_not(d, today) is None]
    if not ok:
        why = visit_day.why_not(days[0], today) if days else None
        last = day_text(visit_day.span(today)[1], today)
        _quick(part, [VISIT[why or "unread"].format(last=last)], trade, wish, v, vf, today)
        return
    got = visit_day.halves_in(free, ok, wish.half)
    if wish.when.first:
        got = got[:1]
    if not got:
        other = visit_day.halves_in(free, ok)
        if wish.half and other:
            lines = [VISIT["half_closed"].format(half=HALF_KO[wish.half])]
        else:
            other = visit_day.nearest(free, ok[0], CHIPS, hol)
            one = len(ok) == 1
            lines = [
                VISIT["closed_day" if one else "closed"].format(
                    vendor_eun=eun, day=day_text(ok[0], today)
                )
            ]
        _say(
            part,
            lines,
            _slot_chips(trade, wish, [(slot_text(d, h, today), d, h) for d, h in other]),
        )
        return
    if len(got) == 1:
        _confirm(part, trade, v, *got[0], wish, f, vf, today)
        return
    if len({d for d, _ in got}) == 1 and wish.half is None:
        lines = [VISIT["half"].format(day=day_text(got[0][0], today))]
    else:
        lines = [VISIT["pick"]]
    _say(part, lines, _slot_chips(trade, wish, [(slot_text(d, h, today), d, h) for d, h in got]))


def _quick(
    part: Part,
    lines: list[str],
    trade: str,
    wish: Wish,
    v: VisitVendorFact,
    vf: VisitFacts,
    today: date,
) -> None:
    """날짜가 없거나 쓸 수 없을 때: 빠른 선택(가장 빠른 날 · 추천 · 주말 · 다음 주 평일) 칩."""
    q = visit_day.quick(v.free, today, vf.holidays, vf.work_start)
    picks = [
        (f"{templates.VISIT_QUICK[k]} {slot_text(d, h, today)}", d, h) for k, (d, h) in q.items()
    ]
    if not picks:  # 공휴일만 빈 날이면 가장 가까운 날 그대로
        picks = [(slot_text(d, h, today), d, h) for d, h in visit_day.halves_in(v.free, v.free)]
    _say(part, lines, _slot_chips(trade, wish, picks))


def _confirm(
    part: Part,
    trade: str,
    v: VisitVendorFact,
    day: date,
    half: Half,
    wish: Wish,
    f: ProjectFacts,
    vf: VisitFacts,
    today: date,
) -> None:
    """확인 카드: 공정 · 업체 · 날짜와 안내 한 줄, [취소] · [실측 요청 보내기]."""
    lines = []
    if wish.when is not None and (said := label(wish.when)):
        lines.append(
            VISIT["read"].format(said_eun=josa(said, "은", "는"), day=day_text(day, today))
        )
    lines.append(VISIT["ask"])
    when = slot_text(day, half, today) + (f" · {name}" if (name := vf.holidays.get(day)) else "")
    rows = [["공정", _ko(trade)], ["업체", v.name], ["날짜", when]]
    card = UiCard(
        kind="visit_confirm",
        title="실측 요청",
        text=VISIT["note"],
        trade=trade,
        table=CompareTable(cols=["", ""], rows=[TableRow(cells=r) for r in rows]),
        choices=[
            Choice(text="취소", route="guide", slot=CANCEL),
            Choice(
                text="실측 요청 보내기", route="guide", slot=SEND,
                value=value(trade, v.vendor_id, day, half, f.rev or 0),
            ),
        ],
    )  # fmt: skip
    _say(part, lines, card)


def result(lines: list[str], state: Result) -> Part:
    """[실측 요청 보내기] · [취소] 뒤 정해 둔 글. 결과는 카드에 실어 화면이 누른 카드를 잠근다."""
    part = Part(route="guide")
    choices = [Choice(text="실측 일정 보기", action="visits")] if state == "sent" else []
    _say(part, lines, UiCard(kind="next_step", result=state, choices=choices))
    return part
