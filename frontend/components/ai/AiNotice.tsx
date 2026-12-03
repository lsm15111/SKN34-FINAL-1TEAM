"use client";
// AI 대화의 알림 줄(업체 응답 · 견적 도착 같은 주요 일). AI 답과 다르게 '알림' 이름표를 단 차분한 상자로 보여요.
// 글 · 단추는 서버 코드가 정한 것만 그려요. 바로 가기는 앱 안 경로만, 이어 묻기는 누르면 그 말을 서버가 준 단추와 같이 바로 보내요(단추는 둘까지).
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import type { AiButton, AiNoticeMsg } from "@/lib/api/chat";
import s from "./AiNotice.module.css";

const inApp = (link: string | null | undefined) => (link && /^\/[^/]/.test(link) ? link : null);

export function AiNotice({ n, onAsk, busy = false }: { n: AiNoticeMsg; onAsk?: (q: string, button?: AiButton) => void; busy?: boolean }) {
  const href = inApp(n.link);
  const go = href && n.action_label ? <Button href={href} variant="secondary" size="sm">{n.action_label}</Button> : null;
  const follow = n.follow_prompt;
  const more = follow && onAsk ? <Button variant="weak" size="sm" disabled={busy} onClick={() => onAsk(follow, n.follow_button ?? undefined)}>{follow}</Button> : null;
  return (
    <div className={s.notice}>
      <Badge tone="mute">알림</Badge>
      <p className={s.text}>{n.text}</p>
      {go || more ? <div className={s.actions}>{go}{more}</div> : null}
    </div>
  );
}
