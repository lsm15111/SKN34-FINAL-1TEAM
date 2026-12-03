// 업체 고르기 정렬 · 필터(12/2 A안, #286). 처음엔 '가견적 낮은 순' · 필터 없음.
// 정렬 순서는 서버 visit.service.SORTS와 같아요(같은 값이면 가견적 낮은 순 · 상호 순).
// 필터에 걸린 업체는 숨기지 않고 흐리게 맨 뒤로 보내요. 이미 담은 업체는 필터에 걸려도 그대로예요.
export type SortKey = "estimate" | "rating" | "reviews" | "reply";
export type FilterKey = "free" | "fast" | "many";
type Card = {
  name: string;
  estimate_total?: number | null;
  rating?: number | string | null;
  review_count: number;
  reply_hours?: number | null;
  visit_fee?: number | null;
  shortlisted?: boolean;
  /** 표준견적서 대비 %(서버 값, 음수면 적어요) · 카드 상태(ok면 고른 일 가견적이 있어요) */
  vs_standard_pct?: number | string | null;
  state?: string;
  /** 그 공정 3가지를 맞추는지(서버 계산 엔진 값) */
  checks?: TradeCheck[];
};

export const SORTS: [SortKey, string][] = [["estimate", "가견적 낮은 순"], ["rating", "평점 높은 순"], ["reviews", "리뷰 많은 순"], ["reply", "답 빠른 순"]];
export const FILTERS: [FilterKey, string][] = [["free", "실측비 없음"], ["fast", "답 빠름"], ["many", "리뷰 30+"]];
/** 필터 칩 기준(공정 3가지 체크는 서버 값을 그대로 써요) */
export const FAST_HOURS = 1;
export const MANY_REVIEWS = 30;

export function checks(c: Card): Record<FilterKey, boolean> {
  return { free: !c.visit_fee, fast: c.reply_hours != null && c.reply_hours <= FAST_HOURS, many: c.review_count >= MANY_REVIEWS };
}

const num = (x: number | string | null | undefined) => (x == null ? null : Number(x));
function byEstimate(a: Card, b: Card): number {
  const ea = a.estimate_total ?? null, eb = b.estimate_total ?? null;
  if ((ea == null) !== (eb == null)) return ea == null ? 1 : -1;
  if (ea != null && eb != null && ea !== eb) return ea - eb;
  return a.name < b.name ? -1 : a.name > b.name ? 1 : 0;
}
const nullsLast = (x: number | null, y: number | null, asc: boolean) =>
  (x == null) !== (y == null) ? (x == null ? 1 : -1) : x == null || y == null || x === y ? 0 : asc ? x - y : y - x;
const CMP: Record<SortKey, (a: Card, b: Card) => number> = {
  estimate: byEstimate,
  rating: (a, b) => nullsLast(num(a.rating), num(b.rating), false) || byEstimate(a, b),
  reviews: (a, b) => b.review_count - a.review_count || byEstimate(a, b),
  reply: (a, b) => nullsLast(a.reply_hours ?? null, b.reply_hours ?? null, true) || byEstimate(a, b),
};

export const passes = (c: Card, on: readonly FilterKey[]) => !!c.shortlisted || on.every((f) => checks(c)[f]);

/** 정렬한 뒤 필터를 통과한(또는 담은) 업체를 앞에, 걸린 업체를 뒤에. pass는 앞쪽 수 */
export function viewCards<T extends Card>(list: readonly T[], sort: SortKey, on: readonly FilterKey[]): { cards: T[]; pass: number } {
  const sorted = [...list].sort(CMP[sort]);
  const ok = sorted.filter((c) => passes(c, on));
  return { cards: [...ok, ...sorted.filter((c) => !passes(c, on))], pass: ok.length };
}

// 공정별 체크리스트(12/2 3C): 공정마다 볼 3가지와 업체마다 맞추는지는 서버 계산 엔진(vendor_score) 값이에요.
// 재재가 업체를 골라 줄 때도 같은 값을 써요. 여기서는 맞춘 수만 세요.
export type TradeCheckKey = "estimate" | "near" | "fast" | "many" | "free";
export type TradeCheck = { key: TradeCheckKey; label: string; ok: boolean };
export type TradeChecklist = { items: { key: TradeCheckKey; label: string }[]; why?: string | null };

/** 업체 하나가 그 공정 3가지 중 무엇을 맞추는지와 맞춘 수 */
export function tradeChecks(c: Card): { items: TradeCheck[]; n: number } {
  const items = c.checks ?? [];
  return { items, n: items.filter((x) => x.ok).length };
}
