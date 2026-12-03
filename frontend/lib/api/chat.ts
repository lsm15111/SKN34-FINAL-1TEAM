// AI 칸(`/ai/*`) 브라우저 쪽. 묻기는 SSE(token · card · done), 나머지는 GET.
// 타입은 백엔드 app/chat/schemas.py와 같은 모양이에요. main.py ROUTERS에 AI router가 들어가고 `pnpm gen:api`를
// 다시 돌리면 schema.d.ts의 AiTurnOut 등으로 바꿔요(b5.md '다른 묶음에 부탁').
import { ApiError, call } from "@/lib/backend/client";

export type AiRoute = "guide" | "trade" | "quote_explanation" | "schedule" | "multi" | "out_of_scope" | "ask_back";
export type AiScreen =
  | "home" | "start" | "standard" | "standard_guest" | "vendors" | "vendor" | "visits" | "visit_request"
  | "pick" | "quotes" | "plan" | "schedule" | "thread";

export type AiChoice = { text: string; route?: AiRoute | null; trade?: string | null; slot?: string | null; value?: string | null; action?: string | null };
export type AiCalc = { label: string; ref: string; qty?: number | null; unit: string; unit_price?: number | null; amount?: number | null; in_total: boolean; note: string };
export type AiDraft = { wish_start?: string | null; wish_end?: string | null; vendors: string[]; formula: string; recommend?: { vendor: string; day: string; half?: "am" | "pm" | null; basis: string } | null };
export type AiTable = { cols: string[]; rows: { cells: string[]; cites: string[] }[]; sources: string[] };
/** 업체 카드 한 줄: 업체 목록 값 그대로(가견적은 업체가 확인한 단가로 낸 부가세 포함 금액) */
export type AiVendor = { vendor_id: string; name: string; rating?: string | null; review_count: number; estimate_total?: number | null; checks: { key: string; label: string; ok: boolean }[]; shortlisted: boolean; sgg?: string; done_count?: number; reply_hours?: number | null };
export type AiCard = { kind: "calc" | "visit_draft" | "open_calendar" | "grade_preview" | "faq" | "choices" | "next_step" | "compare" | "house" | "vendors" | "vendor_pick" | "confirm" | "visit_confirm"; title: string; text: string; choices: AiChoice[]; calc: AiCalc[]; draft?: AiDraft | null; table?: AiTable | null; trade?: string | null; vendors?: AiVendor[]; /** 실측 요청 확인 카드를 누른 결과(누른 카드를 잠가요) */ result?: "sent" | "failed" | "cancelled" | null };
export type AiSource = { ref: string; title: string; kind: string };
export type AiSection = { title: string; sentences: string[]; caution: string; tip: string; source: "card" | "extract" | "llm" | "template" | "calc"; route: AiRoute; trade?: string | null; sources: AiSource[] };
export type AiAsk = { trade: string; slot: string; question: string; options: string[] };
export type AiAnswer = { notice: string; /** 결론 한 줄(굵게) */ lead?: string; /** 업체에 이렇게 요청해 보세요 */ vendor?: string[]; sections: AiSection[]; calc: AiCalc[]; cards: AiCard[]; ask?: AiAsk | null; unknown: string[]; suggest: string[]; failed: boolean };
export type AiTurnOut = { chat_id: string | null; rev: number | null; mode: "free" | "llm"; route: AiRoute; answer: AiAnswer };
export type AiButton = { route: AiRoute; trade?: string | null; slot?: string | null; value?: string | null };
// 확인 카드의 [적용하기]: 서버가 공사 정보를 바꾸므로 누른 뒤 화면을 새로 읽어요
export const APPLY_SLOT = "app.apply";
// 실측 요청 확인 카드의 [실측 요청 보내기]: 실측 요청이 생기므로 누른 뒤 화면을 새로 읽어요
export const VISIT_SEND_SLOT = "app.visit.send";
export type AiTurnIn = { client_key: string; text: string; chat_id?: string | null; context: { screen?: AiScreen | null; project_id?: string | null; ids?: string[] }; button?: AiButton | null };
export type AiFaq = { id: string; question: string; sentences: string[]; tip: string; sources: AiSource[]; actions: string[] };
export type AiThread = { chat_id: string; updated_at: string; preview: string };
/** 저장된 대화 한 줄. notice_kind가 있으면 주요 일 알림 줄(답 줄 하나, 글 · 단추는 서버 코드가 정한 것) */
export type AiMessage = { role: "user" | "assistant"; text: string; turn: number; notice_kind?: string | null; link?: string | null; action_label?: string | null; follow_prompt?: string | null; follow_button?: AiButton | null };
export type AiNoticeMsg = AiMessage & { notice_kind: string };
export type AiThreadDetail = { chat_id: string; rev: number; messages: AiMessage[] };

/** 대화 줄 가운데 알림 줄만(턴 차례) */
export function noticesOf(messages: AiMessage[]): AiNoticeMsg[] {
  return messages.filter((m): m is AiNoticeMsg => !!m.notice_kind).sort((a, b) => a.turn - b.turn);
}

/** 새 알림 줄을 턴 차례로 끼워요(서버 차례와 같게). turnOf: 그 줄의 턴 · 답을 기다리는 질문은 Infinity · 모르면 -1.
 *  noticeTurn: 이미 보인 알림 줄의 턴(아니면 null). 같은 알림은 두 번 넣지 않아요 */
export function placeNotices<T>(items: T[], notices: AiNoticeMsg[], turnOf: (x: T) => number, noticeTurn: (x: T) => number | null, make: (n: AiNoticeMsg) => T): T[] {
  const seen = new Set(items.map(noticeTurn).filter((t): t is number => t != null));
  let out = items;
  for (const n of notices) {
    if (seen.has(n.turn)) continue;
    const i = out.findIndex((x) => turnOf(x) > n.turn);
    out = i < 0 ? [...out, make(n)] : [...out.slice(0, i), make(n), ...out.slice(i)];
  }
  return out;
}

/** 같은 질문을 두 번 눌러도 한 번만 저장되게(서버가 같은 키면 처음 답을 돌려줘요) */
export function newClientKey(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID().replace(/-/g, "") : `${Date.now()}${Math.random().toString(36).slice(2)}`;
}

type Handlers = { onToken?: (text: string, section: number | null) => void; onCard?: (card: AiCard) => void };

/** POST /ai/turns. 오류(401 · 404 · 409 · 422 · 429)는 스트림을 열기 전에 ApiError로 와요. */
export async function askAi(body: AiTurnIn, on: Handlers = {}): Promise<AiTurnOut> {
  let res: Response;
  try {
    res = await fetch("/api/ai/turns", {
      method: "POST",
      credentials: "same-origin",
      headers: { "content-type": "application/json", accept: "text/event-stream" },
      body: JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "network", "서버에 연결하지 못했어요. 잠시 뒤 다시 해 주세요.");
  }
  if (!res.ok || !res.body) {
    const data = await res.json().catch(() => null);
    const e = data?.error;
    throw new ApiError(res.status, e?.code ?? "unknown", e?.message ?? "답을 받지 못했어요. 다시 물어봐 주세요.", e?.fields);
  }
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  let done: AiTurnOut | null = null;
  for (;;) {
    const { value, done: end } = await reader.read();
    buf += dec.decode(value ?? new Uint8Array(), { stream: !end });
    let cut = buf.indexOf("\n\n");
    while (cut >= 0) {
      const block = buf.slice(0, cut);
      buf = buf.slice(cut + 2);
      const name = /^event: (.*)$/m.exec(block)?.[1];
      const raw = /^data: (.*)$/m.exec(block)?.[1];
      if (name && raw) {
        const data = JSON.parse(raw);
        if (name === "token") on.onToken?.(data.text, data.section);
        else if (name === "card") on.onCard?.(data as AiCard);
        else if (name === "done") done = data as AiTurnOut;
        else if (name === "error") throw new ApiError(500, data.code ?? "unknown", data.message ?? "답을 만들지 못했어요.");
      }
      cut = buf.indexOf("\n\n");
    }
    if (end) break;
  }
  if (!done) throw new ApiError(500, "unknown", "답을 끝까지 받지 못했어요. 다시 물어봐 주세요.");
  return done;
}

export const getAiFaq = () => call<AiFaq[]>("GET", "/ai/faq");
export const getAiThreads = (projectId?: string) =>
  call<AiThread[]>("GET", projectId ? `/ai/threads?project_id=${encodeURIComponent(projectId)}` : "/ai/threads");
export const getAiThread = (chatId: string) => call<AiThreadDetail>("GET", `/ai/threads/${encodeURIComponent(chatId)}`);
