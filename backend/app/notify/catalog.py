"""화면 알림 kind · link 목록 (api.md 9장, routes.md 1장 알림 링크 대상). 문자 · 메일은 보내지 않는다(D15 C).

- kind는 notifications.kind(30자)에 그대로 들어가고, 화면이 아이콘 · 묶음을 고르는 데 쓴다.
- link는 v3 화면 경로 꼴이다. `{pid}` 공사 · `{vid}` 실측 요청 · `{did}` 업체 확정 · `{tid}` 대화 · `{trade}` 공종.
- 고객 공사 화면 링크는 `trade={trade}`를 꼭 붙인다(도배 · 목공 공사에서 그 공정 탭 · 창으로 가게, #249 리뷰).
- 처리할 일이 있는 알림은 그 일을 하는 창으로 보낸다: 공사 날짜 · 바꾸기 `schedule?view=dates`, 추가 금액 `view=extra`,
  공사 끝 확인 `view=done`(`/plan` 공정표 창에는 처리 단추가 없다, #249 리뷰).
- dedup_key는 `kind:대상 id[:기한]` 꼴로 같은 일은 한 번만 간다(notify.service.add가 막는다).
- 본문(body)에는 고객 이름 · 연락처 · 동 · 호수를 넣지 않는다(행정동 '동'과 헷갈리지 않게 '동 · 호수', CF-02).
"""

from dataclasses import dataclass
from typing import Literal
from urllib.parse import parse_qs, urlsplit

Who = Literal["customer", "vendor", "admin", "any"]


@dataclass(frozen=True)
class Kind:
    who: Who  # 받는 사람
    link: str  # 화면 경로 꼴
    example: str  # 본문 예 (해요체, 이름 · 연락처 없음)


KINDS: dict[str, Kind] = {
    # ---- 실측 일정 (visit) ----
    "visit_requested": Kind("vendor", "/vendor/requests/{vid}", "새 실측 요청이 왔어요 · 도배"),
    "visit_offered": Kind(
        "customer",
        "/projects/{pid}/visits/{vid}?trade={trade}",
        "마루와벽이 기간을 보냈어요. 날짜를 골라 주세요",
    ),
    "visit_reply_expired": Kind(
        "customer", "/projects/{pid}/visits?trade={trade}", "마루와벽이 48시간 안에 답하지 않았어요"
    ),
    "visit_pick_expired": Kind("vendor", "/vendor/requests/{vid}", "고객이 날짜를 고르지 않았어요"),
    "visit_picked": Kind(
        "vendor", "/vendor/requests/{vid}", "고객이 날짜를 골랐어요. 수락해 주세요"
    ),
    "visit_booked": Kind(
        "any", "/projects/{pid}/visits/{vid}?trade={trade}", "실측이 12.15(화) 오전으로 정해졌어요"
    ),
    "visit_proposed": Kind(
        "customer", "/projects/{pid}/visits/{vid}?trade={trade}", "마루와벽이 다른 날을 제안했어요"
    ),
    "visit_proposal_expired": Kind(
        "vendor", "/vendor/requests/{vid}", "고객이 제안한 날을 고르지 않았어요"
    ),
    "visit_hold_released": Kind(
        "customer",
        "/projects/{pid}/visits/{vid}?trade={trade}",
        "업체가 수락하지 않아 날짜를 다시 골라 주세요",
    ),
    "visit_change_requested": Kind("vendor", "/chat/{tid}", "고객이 실측 일정을 바꾸고 싶어 해요"),
    "visit_change_accepted": Kind("customer", "/chat/{tid}", "업체가 바꾼 일정을 받았어요"),
    "visit_change_countered": Kind("customer", "/chat/{tid}", "업체가 다른 날을 냈어요"),
    "visit_change_expired": Kind("customer", "/chat/{tid}", "업체 답이 없어 원래 일정 그대로예요"),
    "visit_change_withdrawn": Kind(
        "vendor", "/vendor/requests/{vid}", "고객이 실측 일정 바꾸기 요청을 거뒀어요"
    ),
    "visit_repicked": Kind(
        "vendor",
        "/vendor/requests/{vid}",
        "고객이 제안한 날 대신 업체 기간에서 다시 고르기로 했어요",
    ),
    "visit_visited": Kind("vendor", "/vendor/requests/{vid}", "고객이 '실측 받았어요'를 눌렀어요"),
    "visit_cancelled": Kind("vendor", "/vendor/requests/{vid}", "고객이 실측 요청을 취소했어요"),
    "visit_declined": Kind(
        "customer", "/projects/{pid}/visits?trade={trade}", "마루와벽이 이번 요청은 못 받아요"
    ),
    "visit_reminder": Kind(
        "any", "/projects/{pid}/visits/{vid}?trade={trade}", "내일 오전 실측이에요"
    ),
    "visit_no_show": Kind(
        "vendor", "/vendor/requests/{vid}", "고객이 '업체가 안 왔어요'를 눌렀어요"
    ),
    "visit_closed": Kind("vendor", "/vendor/requests/{vid}", "고객이 다른 업체로 정했어요"),
    "visit_vendor_stopped": Kind(
        "customer",
        "/projects/{pid}/visits?trade={trade}",
        "마루와벽이 지금 믿집에서 일할 수 없는 업체라 요청이 닫혔어요 · 다른 업체를 담아 주세요",
    ),
    # ---- 실측 견적서 (quote) ----
    "quote_sent": Kind(
        "customer", "/projects/{pid}/quotes?trade={trade}", "마루와벽이 실측 견적서를 보냈어요"
    ),
    "quote_resent": Kind(
        "customer", "/projects/{pid}/quotes?trade={trade}", "마루와벽이 실측 견적서를 다시 보냈어요"
    ),
    "quote_late": Kind("customer", "/projects/{pid}/visits?trade={trade}", "실측 견적서가 늦어요"),
    "quote_valid_soon": Kind(
        "customer", "/projects/{pid}/quotes?trade={trade}", "견적서 유효기간이 3일 남았어요"
    ),
    "requote_requested": Kind(
        "vendor", "/vendor/requests/{vid}/quote", "고객이 견적서를 다시 받고 싶어 해요"
    ),
    # ---- 업체 확정 · 공사 (schedule) ----
    "deal_confirmed": Kind("vendor", "/vendor/jobs/{did}", "고객이 업체로 확정했어요"),
    "deal_reselected": Kind(
        "vendor", "/vendor/requests/{vid}", "고객이 업체를 다시 고르기로 했어요"
    ),
    "dates_proposed": Kind(
        "customer", "/projects/{pid}/schedule?view=dates&trade={trade}", "공사 날짜가 왔어요"
    ),
    "dates_requested": Kind("vendor", "/vendor/jobs/{did}", "고객이 다른 날짜를 요청했어요"),
    "dates_accepted": Kind("vendor", "/vendor/jobs/{did}", "고객이 공사 날짜를 수락했어요"),
    "dates_due": Kind(
        "any", "/projects/{pid}/schedule?view=dates&trade={trade}", "공사 날짜가 아직 오지 않았어요"
    ),
    "request_due": Kind(
        "any",
        "/projects/{pid}/schedule?view=dates&trade={trade}",
        "다른 날짜 요청에 아직 답이 없어요",
    ),
    "extra_added": Kind(
        "customer",
        "/projects/{pid}/schedule?view=extra&trade={trade}",
        "마루와벽이 추가 금액을 알렸어요",
    ),
    "extra_acked": Kind("vendor", "/vendor/jobs/{did}", "고객이 추가 금액에 답했어요"),
    "work_progress": Kind(
        "customer", "/projects/{pid}/assistant?trade={trade}", "업체가 공사 진행 사진을 올렸어요"
    ),
    "work_done": Kind(
        "customer",
        "/projects/{pid}/schedule?view=done&trade={trade}",
        "업체가 공사를 끝냈다고 알렸어요",
    ),
    "done_remind": Kind(
        "customer",
        "/projects/{pid}/schedule?view=done&trade={trade}",
        "3일 뒤 자동으로 공사가 끝나요",
    ),
    "work_checked": Kind("vendor", "/vendor/jobs/{did}", "고객이 공사 끝을 확인했어요"),
    "auto_done": Kind(
        "any", "/projects/{pid}/review?trade={trade}", "공사가 끝났어요. 리뷰를 남겨 주세요"
    ),
    # ---- 리뷰 · 신고 · 운영 ----
    "review_written": Kind("vendor", "/vendor/reviews", "새 리뷰가 달렸어요"),
    "review_replied": Kind(
        "customer", "/projects/{pid}/review?trade={trade}", "업체가 리뷰에 답글을 달았어요"
    ),
    "report_resolved": Kind("any", "/notifications", "신고를 처리했어요"),
    "vendor_warned": Kind("vendor", "/vendor", "믿집 이용 규칙 안내가 있어요"),
    "vendor_muted": Kind("vendor", "/vendor", "관리자가 채팅 쓰기를 잠시 막았어요"),
    "vendor_suspended": Kind("vendor", "/vendor", "업체 기능이 멈췄어요"),
    "link_checked": Kind("vendor", "/vendor/profile?tab=links", "외부 리뷰 링크를 확인했어요"),
    # ---- 업체 심사 (지금 그대로: vendor_{action}) ----
    "vendor_approve": Kind(
        "vendor", "/vendor", "업체 심사가 끝났어요. 이제 믿집에서 일할 수 있어요"
    ),
    "vendor_needs_info": Kind("vendor", "/vendor", "가입 신청에 보완할 것이 있어요"),
    "vendor_reject": Kind("vendor", "/vendor", "가입 신청이 거절됐어요"),
}


def link(kind: str, **ids: object) -> str:
    """kind의 링크 꼴에 id를 넣는다. 꼴에 없는 이름은 무시하고, 빠진 이름은 KeyError."""
    return KINDS[kind].link.format(**ids)


TRADE_NAME = {
    "dobae": "도배",
    "mokgong": "목공",
    "floor": "마루",
    "tile": "타일",
}


def work_name(sgg: str | None, emd: str | None, trade: str) -> str:
    """업체 알림 본문 끝에 붙이는 공사 이름: '노원구 상계동 도배' (구 · 동까지만, 동이 없으면 '노원구 도배').
    고객 이름 · 연락처 · 아파트 이름 · 동호수는 넣지 않는다. 실측(visit) · 공사(schedule) 알림이 같이 쓴다."""
    place = " ".join(x for x in (sgg, emd) if x)
    return f"{place} {TRADE_NAME.get(trade, trade)}".strip()


@dataclass(frozen=True)
class ChatNotice:
    action: str  # 바로 가기 단추 글
    # 누르면 AI에 그 공종 업체 목록을 묻는 말 꼴({trade}만 넣는다, 업체 목록 앱 단추와 같이 간다). 비우면 단추 하나
    follow: str = ""


# 고객이 할 일이 생기는 주요 일만 그 공사 AI 대화에도 한 줄 남긴다(notify.service.add).
CHAT_KINDS: dict[str, ChatNotice] = {
    "visit_offered": ChatNotice("날짜 고르기"),
    "visit_booked": ChatNotice("실측 일정 보기"),
    "visit_proposed": ChatNotice("제안한 날 보기"),
    "visit_hold_released": ChatNotice("날짜 다시 고르기"),
    "visit_declined": ChatNotice("실측 요청 보기", "다른 {trade} 업체 찾아 줘"),
    "visit_reply_expired": ChatNotice("실측 요청 보기", "다른 {trade} 업체 찾아 줘"),
    "quote_sent": ChatNotice("견적서 확인하기"),
    "quote_resent": ChatNotice("견적서 확인하기"),
    "dates_proposed": ChatNotice("공사 날짜 보기"),
    "extra_added": ChatNotice("추가 금액 보기"),
    "work_done": ChatNotice("공사 끝 확인하기"),
}


@dataclass(frozen=True)
class ChatLine:
    text: str
    link: str
    action: str
    follow: str | None


def chat_line(kind: str, body: str, link: str) -> ChatLine | None:
    """알림 본문 · 링크로 AI 대화 알림 줄을 만든다. 공종은 링크의 trade 값에서 읽어 맨 앞에 둔다
    ('도배 · 마루와벽이 실측 견적서를 보냈어요'). 본문 끝의 ' · 도배'는 앞으로 옮긴 것이라 뺀다.
    본문은 코드가 만든 알림 글이다(업체가 쓴 이유 · 메모는 들어 있지 않다)."""
    spec = CHAT_KINDS.get(kind)
    trade = parse_qs(urlsplit(link).query).get("trade", [""])[0]
    name = TRADE_NAME.get(trade)
    if spec is None or name is None or not link.startswith("/projects/"):
        return None
    text = body.removesuffix(f" · {name}")
    follow = spec.follow.format(trade=name) if spec.follow else None
    return ChatLine(text=f"{name} · {text}", link=link, action=spec.action, follow=follow)
