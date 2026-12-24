import { useEffect, useRef, useState, useReducer, Fragment } from "react";
import { createRoot } from "react-dom/client";
import {
  ArrowUp,
  Mic,
  Settings2,
  Square,
  Plus,
  Play,
  Pause,
  Trash2,
  X,
} from "lucide-react";
import { TitleBar } from "./TitleBar";
import { Session } from "./session";
import { Settings } from "./Settings";
import { Bubble } from "./Bubble";
import { Avatar } from "./Avatar";
import "./style.css";

function App() {
  const [, update] = useReducer((n) => n + 1, 0);
  const [session] = useState(() => new Session(update));
  const [text, setText] = useState("");
  const [settings, setSettings] = useState(false);
  const [sidebar, setSidebar] = useState(true);
  const [menu, setMenu] = useState<{ id: string; x: number; y: number } | null>(
    null,
  );
  const end = useRef<HTMLDivElement>(null);
  const followLatest = useRef(true);
  const { data, recording, recorder, player, preview } = session;
  const messages = [...data.messages];
  for (const pending of session.incoming.values()) {
    if (!messages.some((m) => m.id === pending.id)) messages.push(pending);
  }
  const topic = data.settings.topic;
  const latest = messages.at(-1);
  const topics = new Map<number, string>();
  for (const m of messages) {
    if (m.role === "user" && !topics.has(m.topic))
      topics.set(m.topic, m.text || "英语语音");
  }
  if (!topics.has(topic)) topics.set(topic, "当前话题");
  const setup = () => {
    recorder.cancel();
    setSettings(true);
  };
  useEffect(() => {
    void session.refresh();
    const visibility = () => player.minimize(document.hidden);
    document.addEventListener("visibilitychange", visibility);
    visibility();
    return () => {
      document.removeEventListener("visibilitychange", visibility);
      session.clearReveals();
      recorder.dispose();
      player.reset();
    };
  }, [session, player, recorder]);
  useEffect(() => {
    followLatest.current = true;
    end.current?.scrollIntoView({ block: "end" });
    const last = end.current?.parentElement?.querySelector(
      "article:last-of-type",
    );
    if (!last) return;
    const observer = new ResizeObserver(() => {
      if (followLatest.current) end.current?.scrollIntoView({ block: "end" });
    });
    observer.observe(last);
    return () => observer.disconnect();
  }, [latest?.id, topic]);
  useEffect(() => {
    let hold: number | undefined;
    function clear() {
      window.clearTimeout(hold);
      hold = undefined;
    }
    function down(e: KeyboardEvent) {
      if (e.key === "Escape") {
        clear();
        recorder.cancel();
        setMenu(null);
        return;
      }
      if (
        e.code !== "Space" ||
        e.isComposing ||
        e.repeat ||
        e.altKey ||
        e.metaKey ||
        e.ctrlKey ||
        settings ||
        menu ||
        !data.deepseek
      )
        return;
      if (
        !(e.target instanceof HTMLElement) ||
        e.target.closest(
          "textarea,button,input,select,summary,[contenteditable],dialog",
        )
      )
        return;
      e.preventDefault();
      hold = window.setTimeout(() => {
        if (
          document.hasFocus() &&
          !document.activeElement?.closest(
            "textarea,input,button,dialog,summary,select",
          )
        )
          recorder.start(true);
      }, 280);
    }
    function up(e: KeyboardEvent) {
      if (e.code === "Space") {
        clear();
        recorder.release();
      }
    }
    window.addEventListener("keydown", down);
    window.addEventListener("keyup", up);
    window.addEventListener("blur", clear);
    return () => {
      clear();
      window.removeEventListener("keydown", down);
      window.removeEventListener("keyup", up);
      window.removeEventListener("blur", clear);
    };
  }, [recorder, settings, menu, data.deepseek]);
  function submit() {
    if (session.recovery) return;
    if (!data.deepseek) return setup();
    if (text.trim()) {
      if (new TextEncoder().encode(text.trim()).length > 14000) {
        session.warn("消息过长，请分段发送。");
        return;
      }
      session.send(text.trim(), () => setText((current) => current || text));
      setText("");
    }
  }
  const playMia =
    messages.some((m) => m.role === "assistant" && m.id === session.active) ||
    session.active?.startsWith("example");
  const draft = recording.draft;
  const saving = preview?.status === "saving";
  return (
    <div
      className={sidebar ? "layout" : "layout collapsed"}
      onClick={() => setMenu(null)}
    >
      <TitleBar
        expanded={sidebar}
        toggle={() => setSidebar((value) => !value)}
        onError={session.warn}
      />
      <nav id="sidebar" aria-label="聊天历史" inert={settings}>
        <button
          className="new"
          title="保留历史，从空白上下文开始"
          onClick={() =>
            void session.configure("topic").catch((e) => session.warn(e))
          }
        >
          <Plus />
          重新开始话题
        </button>
        <div className="topics">
          {Array.from(topics)
            .reverse()
            .map(([id, title]) => (
              <button
                key={id}
                aria-current={id === topic}
                onClick={() =>
                  document
                    .getElementById("topic" + id)
                    ?.scrollIntoView({ block: "start" })
                }
              >
                <span>{title}</span>
              </button>
            ))}
        </div>
        <button onClick={setup}>
          <Settings2 />
          练习设置
        </button>
      </nav>
      <main aria-label="聊天框" tabIndex={-1} inert={settings}>
        <div className="partner">
          <Avatar />
          <div
            className={"wave" + (playMia ? " talking" : "")}
            aria-label={playMia ? "Mia 正在说话" : "Mia"}
          >
            {[16, 30, 52, 36, 48, 70, 44, 32, 56, 30, 16].map((height, i) => (
              <i
                key={i}
                style={{
                  height: height + "%",
                  animationDelay: -73 * i + "ms",
                  animationDuration: 1100 + ((i * 79) % 420) + "ms",
                }}
              />
            ))}
          </div>
        </div>
        <div
          className="history"
          onScroll={({ currentTarget: history }) => {
            followLatest.current =
              history.scrollHeight - history.clientHeight - history.scrollTop <
              12;
          }}
          onContextMenu={(e) => {
            const id = (e.target as HTMLElement).closest<HTMLElement>("article")
              ?.dataset.id;
            if (id && data.messages.some((m) => m.id === id)) {
              e.preventDefault();
              setMenu({
                id,
                x: Math.min(innerWidth - 150, e.clientX),
                y: Math.min(innerHeight - 60, e.clientY),
              });
            }
          }}
        >
          {session.ready && !messages.length && (
            <div className="welcome">
              <h2>{data.deepseek ? "今天想聊点什么？" : "Hi, I’m Mia."}</h2>
              {data.deepseek ? (
                <p>点麦克风说英语，也可以打字开始。</p>
              ) : (
                <>
                  <p>
                    选好英语水平，填入你的 DeepSeek 密钥，
                    <br />
                    就能听到 Mia 的第一条语音。
                  </p>
                  <button className="primary" onClick={setup}>
                    设置并开始练习
                  </button>
                </>
              )}
            </div>
          )}
          {messages.map((m, i) => (
            <Fragment key={m.id}>
              {messages[i - 1]?.topic !== m.topic && (
                <div className="divider" id={"topic" + m.topic}>
                  {i === 0 ? "" : "新话题"}
                </div>
              )}
              <Bubble session={session} m={m} />
            </Fragment>
          ))}
          {latest && latest.topic !== topic && (
            <div className="divider" id={"topic" + topic}>
              新话题
            </div>
          )}
          <div ref={end} />
        </div>
        {data.pendingCleanup && (
          <button onClick={() => void session.refresh()}>
            部分音频仍被占用，请关闭占用程序后点击重试清理
          </button>
        )}
        {session.recovery === "failed" && (
          <button onClick={() => void session.refresh()}>
            历史记录未能更新，点击重新核对
          </button>
        )}
        {session.error && (
          <div role="alert">
            {session.error}
            <button
              aria-label="关闭提示"
              onClick={() => {
                session.warn("");
                if (!session.ready) void session.refresh();
              }}
            >
              <X />
            </button>
          </div>
        )}
        <div className={draft ? "composer preview" : "composer"}>
          {draft && preview ? (
            <>
              <textarea
                aria-label="英文转写"
                readOnly
                rows={1}
                value={preview.text}
                aria-busy={preview.status === "working"}
              />
              <div className="row">
                <button
                  disabled={saving}
                  onClick={() => player.play("draft", async () => draft)}
                >
                  {session.active === "draft" ? <Pause /> : <Play />}
                  {session.active === "draft" ? "暂停" : "试听"}{" "}
                  {recording.seconds} 秒
                </button>
                <button
                  disabled={saving}
                  onClick={() => {
                    recorder.cancel();
                    recorder.start(false);
                  }}
                >
                  重录
                </button>
                <button disabled={saving} onClick={() => recorder.cancel()}>
                  丢弃
                </button>
                {preview.status === "error" && (
                  <button
                    disabled={!!session.recovery}
                    onClick={() => session.retryPreview()}
                  >
                    重试转写
                  </button>
                )}
                {preview.status === "working" && (
                  <small role="status">转写中…</small>
                )}
                <button
                  className="primary"
                  disabled={!!session.recovery || preview.status !== "ready"}
                  onClick={() => session.confirmPreview()}
                >
                  {saving ? "保存中…" : "确认发送"}
                </button>
              </div>
            </>
          ) : recording.mode === "idle" ? (
            <>
              <textarea
                rows={1}
                aria-label="聊天消息"
                placeholder="输入消息…"
                value={text}
                onChange={(e) => setText(e.target.value)}
                onKeyDown={(e) => {
                  if (
                    e.key === "Enter" &&
                    !e.shiftKey &&
                    !e.nativeEvent.isComposing
                  ) {
                    e.preventDefault();
                    submit();
                  }
                }}
              />
              <button
                title="录音 · 在聊天区长按空格录音，松开预览"
                aria-label="开始录音"
                onClick={() =>
                  data.deepseek ? recorder.start(false) : setup()
                }
              >
                <Mic />
              </button>
              {text.trim() && (
                <button
                  className="primary"
                  aria-label="发送"
                  disabled={!!session.recovery}
                  onClick={(event) => {
                    if (event.detail < 2) submit();
                  }}
                >
                  <ArrowUp />
                </button>
              )}
            </>
          ) : (
            <>
              <button onClick={() => recorder.cancel()}>取消</button>
              <span>
                {recording.mode === "request"
                  ? "等待麦克风授权…"
                  : "录音中 " + recording.seconds + " 秒"}
                {recording.seconds >= 50 ? " · 60 秒自动停止" : ""}
              </span>
              {recording.mode === "recording" && (
                <button className="primary" onClick={() => recorder.stop()}>
                  <Square />
                  停止
                </button>
              )}
            </>
          )}
        </div>
      </main>
      {menu && (
        <button
          className="menu danger"
          style={{ left: menu.x, top: menu.y }}
          onClick={() => session.remove(menu.id)}
        >
          <Trash2 />
          删除消息
        </button>
      )}
      {settings && (
        <Settings session={session} close={() => setSettings(false)} />
      )}
    </div>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
