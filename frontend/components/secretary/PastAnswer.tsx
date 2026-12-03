// 새로고침 전에 나눈 답(저장된 글, #225)을 다시 그려요. '[도배]' 꺾쇠 줄은 공정 배지로,
// '업체에:' 줄은 '업체에 물어볼 말' 상자로 묶어요. 글은 저장된 그대로이고 화면은 모양만 바꿔요.
import s from "./flow.module.css";

type Part = { kind: "tag"; text: string } | { kind: "ask"; lines: string[] } | { kind: "text"; text: string };

const TAG = /^\[([^\]]{1,10})\]\s*(.*)$/;
const ASK = /^업체에\s*:\s*/;

function parts(text: string): Part[] {
  const out: Part[] = [];
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    if (!line) continue;
    const tag = TAG.exec(line);
    if (tag) {
      out.push({ kind: "tag", text: tag[1] });
      if (tag[2]) out.push({ kind: "text", text: tag[2] });
      continue;
    }
    if (ASK.test(line)) {
      const last = out[out.length - 1];
      const said = line.replace(ASK, "");
      if (last?.kind === "ask") last.lines.push(said);
      else out.push({ kind: "ask", lines: [said] });
      continue;
    }
    out.push({ kind: "text", text: line });
  }
  return out;
}

export function PastAnswer({ text }: { text: string }) {
  if (!text) return <p className={s.past}>답을 다시 불러오지 못했어요.</p>;
  return (
    <div className={s.pastAns}>
      {parts(text).map((x, i) =>
        x.kind === "tag" ? <span key={i} className={s.pastTag}>{x.text}</span>
          : x.kind === "ask" ? (
            <div key={i} className={s.pastAsk}>
              <b>업체에 물어볼 말</b>
              {x.lines.map((l, j) => <p key={j}>{l}</p>)}
            </div>
          ) : <p key={i}>{x.text}</p>,
      )}
    </div>
  );
}
