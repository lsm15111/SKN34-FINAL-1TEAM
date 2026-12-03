"use client";
// 실측 반나절 달력(2026-11-26 팀 피드백 3: '날짜 더 보기'로 줄이 길어지지 않게 달력에서 날을 누르고 오전 · 오후를 골라요).
// 서버가 준 날(days)만 누를 수 있어요. 달력 칸 자리(요일)만 화면에서 맞추고, 고를 수 있는 날은 계산하지 않아요.
// 한 달씩 '2026년 12월' 머리와 ‹ › 로 넘겨 봐요. 칸에는 날짜 숫자만. 고를 수 있는 날은 테두리 칸, 반나절 하나만 남은 날만 '오전'/'오후'를 적어요.
import { useState } from "react";
import { HALF_LABEL, dayParts } from "@/lib/format";
import s from "./HalfCalendar.module.css";

type Half = "am" | "pm";
export type CalDay = { day: string; halves: Half[] };
export type CalPick = { day: string; half: Half };

const WEEK = ["일", "월", "화", "수", "목", "금", "토"];

const weekday = (iso: string) => new Date(`${iso}T00:00:00Z`).getUTCDay();
const pad = (n: number) => String(n).padStart(2, "0");

/** 첫 달 ~ 마지막 달 키(YYYY-MM) 목록 */
function monthKeys(from: string, to: string): string[] {
  const out: string[] = [];
  let [y, m] = from.split("-").map(Number);
  for (let key = `${y}-${pad(m)}`; key <= to; key = `${y}-${pad(m)}`) {
    out.push(key);
    if (++m > 12) { m = 1; y += 1; }
  }
  return out;
}

/** 한 달 칸(1일 앞 · 말일 뒤 빈칸은 요일 자리 맞춤) */
function monthCells(key: string): (string | null)[] {
  const [y, m] = key.split("-").map(Number);
  const last = new Date(Date.UTC(y, m, 0)).getUTCDate();
  const cells: (string | null)[] = Array<string | null>(weekday(`${key}-01`)).fill(null);
  for (let d = 1; d <= last; d++) cells.push(`${key}-${pad(d)}`);
  while (cells.length % 7) cells.push(null);
  return cells;
}

export function HalfCalendar({ days, value, onChange, label }: { days: CalDay[]; value: CalPick | null; onChange: (v: CalPick | null) => void; label: string }) {
  const open = new Map(days.filter((x) => x.halves.length).map((x) => [x.day, x.halves]));
  const sorted = [...open.keys()].sort();
  const [day, setDay] = useState<string | null>(value?.day ?? null);
  const [shown, setShown] = useState<string | null>(null);
  if (!sorted.length) return null;
  const keys = monthKeys(sorted[0].slice(0, 7), sorted[sorted.length - 1].slice(0, 7));
  const want = shown ?? (value?.day ?? sorted[0]).slice(0, 7);
  const idx = Math.max(0, keys.indexOf(want));
  const key = keys[idx];
  const title = `${key.slice(0, 4)}년 ${Number(key.slice(5, 7))}월`;
  const halves = day ? open.get(day) ?? [] : [];
  const p = day ? dayParts(day) : null;
  return (
    <div className={s.wrap}>
      <div className={s.nav}>
        <button type="button" className={s.navBtn} aria-label="이전 달" disabled={idx <= 0} onClick={() => setShown(keys[idx - 1])}>‹</button>
        <b className="mj-num" aria-live="polite">{title}</b>
        <button type="button" className={s.navBtn} aria-label="다음 달" disabled={idx >= keys.length - 1} onClick={() => setShown(keys[idx + 1])}>›</button>
      </div>
      <div className={s.week} aria-hidden="true">
        {WEEK.map((w, i) => <span key={w} className={i === 0 ? `${s.head} ${s.sun}` : i === 6 ? `${s.head} ${s.sat}` : s.head}>{w}</span>)}
      </div>
      <section className={s.month} aria-label={`${label} · ${title}`}>
        <div className={s.grid}>
          {monthCells(key).map((d, i) => {
            if (!d) return <span key={i} className={s.blank} aria-hidden="true" />;
            const x = dayParts(d);
            const hs = open.get(d);
            const wd = weekday(d);
            const tone = wd === 0 ? s.sunNum : wd === 6 ? s.satNum : "";
            if (!hs) return <span key={d} className={`${s.cell} ${tone}`} aria-label={`${x.m}월 ${x.d}일 고를 수 없음`}><span className="mj-num">{x.d}</span></span>;
            const on = day === d;
            const picked = value?.day === d;
            const only = hs.length === 1 ? HALF_LABEL[hs[0]] : null;
            return (
              <button key={d} type="button" aria-pressed={on} aria-label={`${x.m}월 ${x.d}일 ${x.w}요일${only ? ` ${only}만` : ""}${picked ? ` ${HALF_LABEL[value!.half]} 고름` : ""}`}
                className={[s.cell, s.open, tone, on ? s.on : "", picked ? s.picked : ""].join(" ")} onClick={() => setDay(on ? null : d)}>
                <span className="mj-num">{x.d}</span>
                {picked ? <small>{HALF_LABEL[value!.half]}</small> : only ? <small className={s.only}>{only}</small> : null}
              </button>
            );
          })}
        </div>
      </section>
      {day && p ? (
        <div className={s.halves} role="group" aria-label={`${p.m}.${p.d} ${p.w} 반나절`}>
          <b className="mj-num">{p.m}월 {p.d}일 ({p.w})</b>
          {(["am", "pm"] as Half[]).map((h) => {
            const ok = halves.includes(h);
            const on = value?.day === day && value.half === h;
            return (
              <button key={h} type="button" className={on ? `${s.half} ${s.halfOn}` : s.half} disabled={!ok} aria-pressed={on}
                onClick={() => onChange(on ? null : { day, half: h })}>
                {HALF_LABEL[h]}{ok ? "" : " 마감"}
              </button>
            );
          })}
        </div>
      ) : <p className={s.note}>테두리 있는 날을 누르면 오전 · 오후를 골라요.</p>}
    </div>
  );
}
