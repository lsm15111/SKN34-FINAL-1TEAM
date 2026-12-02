// 내 공사 카드 공정 줄. 화면 글만 만들고 금액 · 날짜는 계산하지 않아요.

export type TrackIn = { trade: string; current: number };
/** 업체 한 곳: 공정 · 상태 말 · 상태 색 · 고객 차례인지 */
export type VendorIn = { trade: string; label: string; tone: string; mine: boolean };
export type StateCount = { label: string; tone: string; n: number };
export type TrackRow = { trade: string; index: number; vendors: number; states: StateCount[]; mine: number };

/** 한 카드에 펴 두는 공정 줄 수. 넘으면 나머지는 접어요 */
export const SHOW_TRACKS = 4;

/** 공사 순서(order)대로. 순서에 없는 공정은 받은 순서 그대로 뒤에 */
export function byOrder<T extends { trade: string }>(xs: readonly T[], order: readonly string[]): T[] {
  const at = (t: string) => {
    const i = order.indexOf(t);
    return i < 0 ? order.length : i;
  };
  return xs
    .map((x, i) => ({ x, i }))
    .sort((a, b) => at(a.x.trade) - at(b.x.trade) || a.i - b.i)
    .map(({ x }) => x);
}

/** 공정 줄: 단계 칸(0부터) · 업체 수 · 상태별 수(고객 차례 먼저) · 고객 차례 수 */
export function trackRows(tracks: readonly TrackIn[], vendors: readonly VendorIn[], order: readonly string[], index: (current: number) => number): TrackRow[] {
  return byOrder(tracks, order).map((t) => {
    const own = vendors.filter((v) => v.trade === t.trade);
    const states: StateCount[] = [];
    for (const v of own) {
      const hit = states.find((x) => x.label === v.label);
      if (hit) hit.n += 1;
      else states.push({ label: v.label, tone: v.tone, n: 1 });
    }
    states.sort((a, b) => Number(b.tone === "todo") - Number(a.tone === "todo"));
    return { trade: t.trade, index: index(t.current), vendors: own.length, states, mine: own.filter((v) => v.mine).length };
  });
}

/** 공정 줄 아래 작은 글: '업체 3곳 · 수락 기다림' · '업체 3곳 · 날짜 고를 차례 1 · 수락 기다림 2'. 업체가 없으면 빈 글 */
export function vendorLine(r: Pick<TrackRow, "vendors" | "states">): string {
  if (!r.vendors) return "";
  if (r.states.length === 1) return `업체 ${r.vendors}곳 · ${r.states[0].label}`;
  return [`업체 ${r.vendors}곳`, ...r.states.map((x) => `${x.label} ${x.n}`)].join(" · ");
}
