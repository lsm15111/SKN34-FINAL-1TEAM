// 실측 요청 확인 카드: 공정 · 업체 · 날짜와 안내 한 줄, [취소] · [실측 요청 보내기].
// 누른 뒤 서버 결과로 잠가요(보냈어요 · 못 보냈어요 · 취소했어요). 답을 못 받으면 다시 누를 수 있어요(서버도 중복을 막아요).
"use client";

import { useState } from "react";
import { Button } from "@/components/ui/Button";
import { VISIT_SEND_SLOT, type AiButton, type AiCard, type AiTurnOut } from "@/lib/api/chat";
import s from "./VisitConfirm.module.css";

type Done = "sent" | "failed" | "cancelled";
export type OnPick = (text: string, b?: AiButton) => void | Promise<AiTurnOut | null | undefined>;

const LOCKED: Record<Done, string> = { sent: "보냈어요", failed: "못 보냈어요", cancelled: "취소했어요" };
// 탭을 옮겨 카드가 다시 그려져도 잠긴 채로(카드마다)
const locks = new WeakMap<AiCard, Done>();

export function VisitConfirm({ card, onPick }: { card: AiCard; onPick?: OnPick }) {
  const [done, setDone] = useState<Done | null>(() => locks.get(card) ?? null);
  const [pressed, setPressed] = useState<number | null>(null);

  async function press(i: number) {
    const c = card.choices[i];
    if (done || pressed !== null || !c || !onPick) return;
    setPressed(i);
    try {
      const out = await onPick(c.text, { route: c.route ?? "guide", trade: c.trade, slot: c.slot, value: c.value });
      const got = out?.answer.cards.find((x) => x.result)?.result;
      if (got) {
        locks.set(card, got);
        setDone(got);
      }
    } finally {
      setPressed(null);
    }
  }

  return (
    <section className={s.card} aria-label={card.title || "실측 요청"}>
      <dl className={s.rows}>
        {(card.table?.rows ?? []).map((r) => (
          <div key={r.cells[0]} className={s.row}>
            <dt>{r.cells[0]}</dt>
            <dd>{r.cells[1]}</dd>
          </div>
        ))}
      </dl>
      {card.text ? <p className={s.note}>{card.text}</p> : null}
      {done ? (
        <p className={done === "sent" ? `${s.locked} ${s.sent}` : s.locked} role="status">{LOCKED[done]}</p>
      ) : (
        <div className={s.actions}>
          {card.choices.map((c, i) => {
            const send = c.slot === VISIT_SEND_SLOT;
            return (
              <Button key={c.slot ?? i} variant={send ? "primary" : "secondary"} busy={pressed === i} disabled={pressed !== null} onClick={() => void press(i)}>
                {pressed === i && send ? "보내는 중" : c.text}
              </Button>
            );
          })}
        </div>
      )}
    </section>
  );
}
