// 옆 AI 칸 · 폰 전체 화면 AI (C09 · D01 · D03 · D06~D08 · D15~D19). 자리는 B4의 WithAside · AsidePanel이고, 내용은 여기(B5).
// - 사용자 · 프로젝트는 서버가 세션으로 정해요. 화면은 보던 화면(screen)과 프로젝트 id만 보내요.
// - 처음 열 때 AI 알림 한 번(AI 기본법 · 9판 C09). 닫은 것은 이 기기에만 기억해요(실패해도 다시 보여 줄 뿐).
// - 같은 공사 화면 사이를 옮겨도 layout이 이 조각을 그대로 두면 대화가 이어져요(F7 A).
"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { AsidePanel } from "@/components/site/AsideSlot";
import { useLiveEvent } from "@/components/site/LiveProvider";
import { Button } from "@/components/ui/Button";
import { errorText } from "@/lib/backend/client";
import { APPLY_SLOT, askAi, getAiThread, newClientKey, noticesOf, placeNotices, VISIT_SEND_SLOT, type AiButton, type AiNoticeMsg, type AiScreen, type AiTurnOut } from "@/lib/api/chat";
import { AiAnswer } from "./AiAnswer";
import { AiNotice } from "./AiNotice";
import s from "./ai.module.css";

const NOTICE = "AI가 답해요. 금액 · 날짜는 믿집 계산을 그대로 보여 주고, 저장 · 확정은 하지 않아요.";
const NOTICE_KEY = "mj-ai-notice-seen";
const MAX = 1000;
const CHIPS: Partial<Record<AiScreen, string[]>> = {
  standard: ["철거는 왜 합계에 안 들어가요?", "합지랑 실크는 뭐가 달라요?", "며칠 걸려요?"],
  vendors: ["가견적은 어떻게 나와요?", "업체 견적은 왜 달라요?"],
  vendor: ["가견적은 어떻게 나와요?", "실측은 돈이 들어요?"],
  visits: ["실측 날짜는 어떻게 정해요?", "업체가 언제 답해 줘요?"],
  visit_request: ["실측 일정 요청 초안 만들어 줘", "실측 날짜는 어떻게 정해요?"],
  quotes: ["실측 견적서 두 곳은 어떻게 비교해요?"],
  plan: ["공사 순서가 어떻게 돼요?"],
};
const PLACEHOLDER: Partial<Record<AiScreen, string>> = {
  standard: "이 견적서에 대해 물어보세요", visits: "일정에 대해 물어보세요", visit_request: "일정에 대해 물어보세요",
};

/** turn: 저장된 턴(답을 기다리는 동안 Infinity, 저장되지 않았으면 -1). 알림 줄을 서버 차례대로 끼우는 데 써요 */
type Msg = { role: "user"; key: string; text: string; turn: number } | { role: "ai"; key: string; out: AiTurnOut } | { role: "notice"; n: AiNoticeMsg };
const turnOf = (m: Msg) => (m.role === "notice" ? m.n.turn : m.role === "user" ? m.turn : m.out.rev ? m.out.rev - 1 : -1);
const answered = (m: Msg[], turn: number): Msg[] => m.map((x) => (x.role === "user" && x.turn === Infinity ? { ...x, turn } : x));

function seenNotice(): boolean {
  try {
    return window.localStorage.getItem(NOTICE_KEY) === "1";
  } catch {
    return false;
  }
}

export function AiPanel({ screen, projectId, ids, embed = false, draft }: {
  screen: AiScreen;
  projectId?: string;
  /** 보던 것(실측 · 업체 id 등, 5개까지). 서버가 본인 것인지 다시 봐요 */
  ids?: string[];
  /** 예전 '보는 중' 줄 글. 11-19부터 보이지 않아요(부르는 쪽 호환으로만 받아요) */
  context?: string;
  /** 다른 옆 칸 안에 끼울 때(예: 확정 공정표 '공사 전 할 일' 칸 아래). 칸 틀(AsidePanel) 없이 대화 · 입력만 그려요 */
  embed?: boolean;
  /** 밖에서 넣어 주는 물을 말(백과 '이 글 물어보기' · 비서 화면 플랜의 질문 단추). key가 바뀔 때마다 입력 칸에 넣어요. 보내기는 사람이 눌러요 */
  draft?: { text: string; key: number };
}) {
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [chatId, setChatId] = useState<string | null>(null);
  const [text, setText] = useState("");
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState(false); // 서버 그림과 같게 시작하고, 열린 뒤 이 기기 기록을 봐요
  useEffect(() => {
    if (!seenNotice()) setNotice(true);
  }, []);
  const draftKey = draft?.key;
  useEffect(() => {
    if (draft) setText(draft.text.slice(0, MAX));
    // key가 같으면 같은 초안이라 다시 넣지 않아요
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draftKey]);

  function closeNotice() {
    setNotice(false);
    try {
      window.localStorage.setItem(NOTICE_KEY, "1");
    } catch {
      /* 저장이 막혀도 다음에 한 번 더 보일 뿐이에요 */
    }
  }

  /** 받은 답을 돌려줘요(실측 요청 확인 카드가 결과로 잠가요). 못 받으면 null */
  async function send(q: string, button?: AiButton): Promise<AiTurnOut | null> {
    const t = q.trim().slice(0, MAX);
    if (!t || busy) return null;
    setBusy(true);
    setError("");
    const key = newClientKey();
    setMsgs((m) => [...m, { role: "user", key, text: t, turn: Infinity }]);
    setText("");
    try {
      const out = await askAi({
        client_key: key, text: t, chat_id: chatId,
        context: { screen, project_id: projectId ?? null, ids: ids?.slice(0, 5) ?? [] }, button: button ?? null,
      });
      if (out.chat_id) setChatId(out.chat_id);
      setMsgs((m) => [...answered(m, out.rev ? out.rev - 1 : -1), { role: "ai", key, out }]);
      if (button?.slot === APPLY_SLOT || button?.slot === VISIT_SEND_SLOT) router.refresh();
      return out;
    } catch (e) {
      setMsgs((m) => answered(m, -1));
      setError(errorText(e));
      return null;
    } finally {
      setBusy(false);
    }
  }

  // 이 공사 AI 대화에 알림 줄이 생기면(ai_notice) 열린 대화를 조용히 다시 읽어 알림 줄만 끼워요.
  // 아직 대화가 없으면 그 대화를 이어요(지난 질문 · 답 뒤에 온 알림만 보여요)
  useLiveEvent("ai_notice", (e) => {
    if (e.type !== "ai_notice" || !projectId || e.data.project_id !== projectId) return;
    if (chatId && chatId !== e.data.chat_id) return;
    void pull(e.data.chat_id, !chatId);
  });
  async function pull(id: string, adopt: boolean) {
    let ns: AiNoticeMsg[];
    try {
      const d = await getAiThread(id);
      const said = Math.max(0, ...d.messages.filter((m) => !m.notice_kind).map((m) => m.turn));
      ns = noticesOf(d.messages).filter((n) => !adopt || n.turn > said);
    } catch {
      return; // 못 읽어도 알림 종 · 다음에 열 때 보여요
    }
    if (!ns.length) return;
    if (adopt) setChatId((c) => c ?? id);
    setMsgs((m) => placeNotices(m, ns, turnOf, (x) => (x.role === "notice" ? x.n.turn : null), (n): Msg => ({ role: "notice", n })));
  }

  const chips = msgs.length ? [] : CHIPS[screen] ?? ["처음이라 순서를 알고 싶어요", "표준견적서는 업체 견적이에요?"];
  const foot = (
    <>
      {chips.length ? (
        <div className={s.choices}>
          {chips.map((c) => <Button key={c} variant="weak" size="sm" onClick={() => send(c)}>{c}</Button>)}
        </div>
      ) : null}
      {error ? <p className={s.error} role="alert">{error}</p> : null}
      <form className={s.composer} onSubmit={(e) => { e.preventDefault(); void send(text); }}>
        <label className="mj-sr" htmlFor="ai-input">AI에게 물을 말</label>
        <textarea
          id="ai-input" className={s.input} rows={1} maxLength={MAX} value={text}
          placeholder={PLACEHOLDER[screen] ?? "궁금한 걸 물어보세요"} onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void send(text); } }}
        />
        <Button type="submit" busy={busy} disabled={!text.trim()}>{busy ? "답 기다리는 중" : "보내기"}</Button>
      </form>
    </>
  );

  const body = (
      <div className={s.msgs} aria-live="polite">
        {notice ? (
          <div className={s.notice1}>
            <p>{NOTICE}</p>
            <div><Button variant="secondary" size="sm" onClick={closeNotice}>알겠어요</Button></div>
          </div>
        ) : null}
        {msgs.map((m) =>
          m.role === "user" ? (
            <p key={m.key} className={s.user}>{m.text}</p>
          ) : m.role === "notice" ? (
            <AiNotice key={`n${m.n.turn}`} n={m.n} onAsk={(q, b) => void send(q, b)} busy={busy} />
          ) : (
            <AiAnswer key={`a${m.key}`} answer={m.out.answer} projectId={projectId} onPick={(q, b) => send(q, b)} />
          ),
        )}
      </div>
  );
  if (embed) {
    return (
      <div className={s.embed}>
        {body}
        {foot}
      </div>
    );
  }
  return (
    <AsidePanel title="AI 채팅" listLabel="AI 대화" foot={foot}>
      {body}
    </AsidePanel>
  );
}
