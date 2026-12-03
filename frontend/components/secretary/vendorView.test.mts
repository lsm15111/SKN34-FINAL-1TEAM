// 업체 정렬 · 필터(12/2 A안) 시험: pnpm test:unit
import assert from "node:assert/strict";
import { test } from "node:test";
import { checks, tradeChecks, viewCards, type TradeCheck } from "./vendorView.ts";

const A = { name: "바른목공", estimate_total: 1350000, rating: "4.2", review_count: 33, reply_hours: 1, visit_fee: 0 };
const B = { name: "새솜목공", estimate_total: 1282500, rating: "4.8", review_count: 6, reply_hours: 3, visit_fee: 0 };
const C = { name: "품격목공", estimate_total: 1755000, rating: "4.9", review_count: 45, reply_hours: null, visit_fee: 50000 };
const D = { name: "한값목공", estimate_total: 1215000, rating: "3.3", review_count: 34, reply_hours: 18, visit_fee: 0 };
const E = { name: "준비목공", estimate_total: null, rating: null, review_count: 0, reply_hours: null, visit_fee: 0 };
const L = [A, B, C, D, E];
const names = (r: { cards: { name: string }[] }) => r.cards.map((c) => c.name);

test("처음: 가견적 낮은 순 · 필터 없음 · 다 통과", () => {
  const r = viewCards(L, "estimate", []);
  assert.deepEqual(names(r), ["한값목공", "새솜목공", "바른목공", "품격목공", "준비목공"]);
  assert.equal(r.pass, 5);
});

test("정렬은 서버와 같은 순서(빈 값은 뒤 · 같으면 가견적 순)", () => {
  assert.deepEqual(names(viewCards(L, "rating", [])), ["품격목공", "새솜목공", "바른목공", "한값목공", "준비목공"]);
  assert.deepEqual(names(viewCards(L, "reviews", [])), ["품격목공", "한값목공", "바른목공", "새솜목공", "준비목공"]);
  assert.deepEqual(names(viewCards(L, "reply", [])), ["바른목공", "새솜목공", "한값목공", "품격목공", "준비목공"]);
});

test("필터에 걸린 업체는 뒤로(숨기지 않음) · 통과 수", () => {
  const r = viewCards(L, "reviews", ["free"]);
  assert.deepEqual(names(r), ["한값목공", "바른목공", "새솜목공", "준비목공", "품격목공"]);
  assert.equal(r.pass, 4);
});

test("담은 업체는 필터에 걸려도 앞에 그대로", () => {
  const r = viewCards([...L.filter((c) => c !== C), { ...C, shortlisted: true }], "estimate", ["free", "fast"]);
  assert.deepEqual(names(r).slice(0, 2), ["바른목공", "품격목공"]);
  assert.equal(r.pass, 2);
});

test("체크 3가지 기준", () => {
  assert.deepEqual(checks(A), { free: true, fast: true, many: true });
  assert.deepEqual(checks(C), { free: false, fast: false, many: true });
  assert.deepEqual(checks(E), { free: true, fast: false, many: false });
});

test("공정 3가지 체크는 서버 값 그대로 · 맞춘 수", () => {
  const got: TradeCheck[] = [
    { key: "estimate", label: "고른 일 가견적 있음", ok: true },
    { key: "near", label: "표준견적서와 ±10% 안", ok: false },
    { key: "fast", label: "답 1시간 안", ok: true },
  ];
  const r = tradeChecks({ ...A, checks: got });
  assert.equal(r.n, 2);
  assert.deepEqual(r.items.map((x) => x.key), ["estimate", "near", "fast"]);
  // 서버 값이 없으면 0/0
  assert.deepEqual(tradeChecks(E), { items: [], n: 0 });
});
