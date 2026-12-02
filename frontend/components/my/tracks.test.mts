// 내 공사 카드 공정 줄 시험: pnpm test:unit
import assert from "node:assert/strict";
import { test } from "node:test";
import { foldNames } from "../../lib/format.ts";
import { byOrder, trackRows, vendorLine } from "./tracks.ts";

const ORDER = ["mokgong", "tile", "floor", "dobae"];
const idx = (c: number) => Math.max(0, Math.min(7, c - 1));

test("공정 줄은 공사 순서대로, 모르는 공정은 뒤에 받은 순서로", () => {
  const xs = [{ trade: "dobae" }, { trade: "paint" }, { trade: "mokgong" }, { trade: "elec" }, { trade: "floor" }];
  assert.deepEqual(byOrder(xs, ORDER).map((x) => x.trade), ["mokgong", "floor", "dobae", "paint", "elec"]);
});

test("업체 상태는 공정마다 모아 세고 고객 차례를 먼저 둬요", () => {
  const rows = trackRows(
    [{ trade: "dobae", current: 4 }, { trade: "mokgong", current: 4 }],
    [
      { trade: "dobae", label: "수락 기다림", tone: "wait", mine: false },
      { trade: "dobae", label: "날짜 고를 차례", tone: "todo", mine: true },
      { trade: "dobae", label: "수락 기다림", tone: "wait", mine: false },
      { trade: "mokgong", label: "확정", tone: "ok", mine: false },
    ],
    ORDER,
    idx,
  );
  assert.deepEqual(rows.map((r) => r.trade), ["mokgong", "dobae"]);
  assert.equal(rows[1].index, 3);
  assert.equal(rows[1].vendors, 3);
  assert.equal(rows[1].mine, 1);
  assert.deepEqual(rows[1].states, [
    { label: "날짜 고를 차례", tone: "todo", n: 1 },
    { label: "수락 기다림", tone: "wait", n: 2 },
  ]);
  assert.equal(vendorLine(rows[1]), "업체 3곳 · 날짜 고를 차례 1 · 수락 기다림 2");
  assert.equal(vendorLine(rows[0]), "업체 1곳 · 확정");
});

test("업체가 없는 공정은 작은 글이 없어요", () => {
  const [r] = trackRows([{ trade: "floor", current: 3 }], [], ORDER, idx);
  assert.equal(vendorLine(r), "");
});

test("이름은 셋까지 다 쓰고, 넷부터는 앞 둘 + 외 N", () => {
  assert.equal(foldNames(["목공", "마루", "도배"]), "목공 · 마루 · 도배");
  assert.equal(foldNames(["목공", "타일", "마루", "도배"]), "목공 · 타일 외 2");
  assert.equal(foldNames([]), "");
});
