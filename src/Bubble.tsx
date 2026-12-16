import { useState } from "react";
import { Pause, Play, Languages, Volume2 } from "lucide-react";
import { type Session, type Stage, type Message, sound } from "./session";

type Props = { session: Session; m: Message };
const names: Record<Stage, string> = {
  chat: "回复",
  detect: "人声检测",
  transcribe: "转写",
  synthesize: "合成",
  analyze: "语言评分",
  soe: "发音评测",
  translate: "翻译",
};
function Task({ session, m, stage }: Props & { stage: Stage }) {
  const name = names[stage];
  if (session.busy(m.id, stage)) return <small>{name}中…</small>;
  return (
    <div className="failure">
      {m.errors[stage] || name + "未完成"}{" "}
      <button onClick={() => session.retry(m, stage)}>重试{name}</button>
    </div>
  );
}
function Feedback({ session, m }: Props) {
  const r = m.report;
  const s = m.scores;
  const enabled = m.consent && m.consent === session.data.settings.consent;
  const pending = (stage: Stage) =>
    session.busy(m.id, stage) ? "分析中" : "评测失败";
  const language = (field: "grammar" | "structure") =>
    !m.text
      ? "等待转写"
      : (r?.[field].score ??
        (r && !r[field].invalid ? "样本不足" : pending("analyze")));
  const voice = (field: "accuracy" | "fluency") =>
    s?.[field] ?? (enabled ? pending("soe") : "未启用");
  return (
    <details className="feedback">
      <summary>
        {m.text && !r && !session.busy(m.id, "analyze") && m.errors.analyze ? (
          "语言评分失败 · 展开查看原因"
        ) : (
          <>
            语法 {language("grammar")} · 结构 {language("structure")}
          </>
        )}{" "}
        · 发音 {voice("accuracy")} · 流利度 {voice("fluency")}
      </summary>
      {m.text && <p>依据转写 · {m.text}</p>}
      {r && (
        <>
          <p>语法 · {r.grammar.reason}</p>
          <p>句子结构 · {r.structure.reason}</p>
          {r.issues.map(({ quote, explanation }, i) => (
            <p key={i}>
              “{quote}” · {explanation}
            </p>
          ))}
          {r.rewrite && (
            <div className="rewrite">
              {r.rewrite}
              <button
                onClick={() =>
                  session.player.play("example" + m.id, () =>
                    sound(m.id, "example"),
                  )
                }
              >
                <Volume2 />
                听示范
              </button>
            </div>
          )}
        </>
      )}
      {m.text && (!r || r.partial) && (
        <Task session={session} m={m} stage="analyze" />
      )}
      {enabled && (s?.accuracy == null || s.fluency == null) && (
        <Task session={session} m={m} stage="soe" />
      )}
      {!enabled && m.errors.soe && <small>{m.errors.soe}</small>}
    </details>
  );
}
export function Bubble({ session, m }: Props) {
  const [open, setOpen] = useState(false);
  const [translated, setTranslated] = useState(false);
  const ai = m.role === "assistant";
  const playing = session.active === m.id;
  const english = session.data.settings.english;
  const streaming = session.player.streamState(m.id);
  const reveal = session.reveals.get(m.id);
  const fallback = ai && !m.audio && !session.busy(m.id, "synthesize");
  const shown =
    !ai || open || fallback
      ? m.text
      : english
        ? (reveal?.visible ?? m.text)
        : "";
  const fullControl = ai &&
    m.text &&
    !fallback &&
    (!english || (reveal && !open)) && (
      <button onClick={() => setOpen(!open)}>
        {open ? "收起" : "查看全文"}
      </button>
    );
  const provisional = m.parent && session.incoming.get(m.parent)?.id === m.id;
  return (
    <article className={m.role} data-id={m.id}>
      <div className="bubble">
        {streaming && !m.audio && (
          <button
            className="listen"
            onClick={() => session.player.toggleStream(m.id)}
          >
            {streaming === "暂停" ? <Pause /> : <Play />}
            {streaming}
          </button>
        )}
        {m.audio && (
          <div className="row">
            <button
              className="listen"
              onClick={() => session.player.play(m.id, () => sound(m.id))}
            >
              {playing ? <Pause /> : <Play />}
              {playing
                ? "暂停"
                : ai
                  ? "播放语音"
                  : Math.ceil(m.seconds) + " 秒"}
            </button>
            {ai && (
              <button
                onClick={() =>
                  session.player.play(m.id, () => sound(m.id), 0.75)
                }
              >
                0.75×
              </button>
            )}
            {fullControl}
          </div>
        )}
        {!m.audio && fullControl}
        {shown && <p lang={ai || m.voice ? "en" : undefined}>{shown}</p>}
        {ai && (
          <>
            {!m.audio && <Task session={session} m={m} stage="synthesize" />}
            {provisional ? null : m.errors.translate ||
              session.busy(m.id, "translate") ? (
              <Task session={session} m={m} stage="translate" />
            ) : (
              <button
                onClick={() => {
                  if (!m.translation) session.translate(m);
                  setTranslated(!translated);
                }}
              >
                <Languages />
                {translated && m.translation ? "收起译文" : "中文翻译"}
              </button>
            )}
            {translated && m.translation && <p>{m.translation}</p>}
          </>
        )}
        {m.voice && !m.text && (
          <Task
            session={session}
            m={m}
            stage={m.detected ? "transcribe" : "detect"}
          />
        )}
        {!ai && m.text && !m.replied && (
          <Task session={session} m={m} stage="chat" />
        )}
      </div>
      {m.voice &&
        (m.text || m.scores || m.errors.soe || session.busy(m.id, "soe")) && (
          <Feedback session={session} m={m} />
        )}
    </article>
  );
}
