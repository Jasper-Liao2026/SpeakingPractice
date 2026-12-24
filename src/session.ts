import { CharacterReveal } from "./reveal";
import { Channel, invoke } from "@tauri-apps/api/core";
import { Player, Recorder, Segments, type RecordState } from "./media";

type Dimension = { score: number | null; reason: string; invalid?: boolean };
type Report = {
  grammar: Dimension;
  structure: Dimension;
  issues: { quote: string; explanation: string }[];
  rewrite: string;
  partial?: boolean;
};
export type Message = {
  id: string;
  topic: number;
  role: "assistant" | "user";
  parent: string | null;
  text: string;
  audio: boolean;
  voice: boolean;
  seconds: number;
  consent: string | null;
  detected: boolean;
  replied: boolean;
  translation: string | null;
  report: Report | null;
  scores: { accuracy: number | null; fluency: number | null } | null;
  errors: Record<string, string>;
};
export type Stage =
  | "detect"
  | "transcribe"
  | "chat"
  | "analyze"
  | "soe"
  | "synthesize"
  | "translate";
export type Data = {
  messages: Message[];
  settings: {
    topic: number;
    level: string;
    english: boolean;
    consent: string | null;
  };
  deepseek: boolean;
  soe: boolean;
  pendingCleanup: boolean;
};
export const cost = "本次重试可能再次产生费用，继续吗？";
// 与隔离宿主的断线错误一致。仅重新读取快照，不重发任何业务请求。
const disconnected = "后端连接中断，请先核对历史记录。未自动重发请求。";

export async function sound(id: string, command = "audio") {
  const data = await invoke<ArrayBuffer>(command, { id });
  return new Blob([data], { type: "audio/wav" });
}

// 将保存动作、同话题对话与合成分开排队，评分独立返回。
class Serial {
  private tail = Promise.resolve();
  run(task: () => Promise<void>) {
    const result = this.tail.then(task);
    this.tail = result.catch(() => {});
    return result;
  }
}
type Preview = {
  id?: string;
  status: "working" | "silent" | "error" | "ready" | "saving";
  text: string;
};

export class Session {
  preview?: Preview;
  data: Data = {
    messages: [],
    settings: { topic: 1, level: "B1", english: false, consent: null },
    deepseek: false,
    soe: false,
    pendingCleanup: false,
  };
  ready = false;
  recovery: "checking" | "failed" | null = null;
  error = "";
  active: string | null = null;
  recording: RecordState = { mode: "idle", seconds: 0 };
  player = new Player(
    (id) => {
      this.active = id;
      this.change();
    },
    (e) => this.warn(e),
  );
  recorder = new Recorder(
    (record) => {
      this.recording = record;
      if (record.draft) void this.transcribe(record.draft);
      else {
        this.clearPreview();
        this.player.remove("draft");
      }
      this.change();
    },
    (e) => this.warn(e),
    (blocked) => this.player.block(blocked),
  );
  private clearPreview() {
    const current = this.preview;
    this.preview = undefined;
    if (current?.id && current.status !== "saving")
      void invoke("discard_preview", { id: current.id }).catch(this.warn);
  }

  retryPreview() {
    if (this.preview?.status === "error" && this.recording.draft)
      void this.transcribe(this.recording.draft);
  }

  private async transcribe(blob: Blob) {
    this.clearPreview();
    const attempt: Preview = { status: "working", text: "正在转写英文…" };
    this.preview = attempt;
    this.change();
    try {
      const id = await invoke<string>("begin_preview");
      if (this.preview !== attempt) {
        await invoke("discard_preview", { id });
        return;
      }
      attempt.id = id;
      const bytes = await blob.arrayBuffer();
      if (this.preview !== attempt) return;
      const progress = new Channel<string>((text) => {
        if (this.preview !== attempt || attempt.status !== "working") return;
        attempt.text = text;
        this.change();
      });
      const text = await invoke<string | null>("preview", {
        id,
        wav: Array.from(new Uint8Array(bytes)),
        progress,
      });
      if (this.preview !== attempt) return;
      if (text === null) {
        attempt.status = "silent";
        attempt.text = "未检测到有效人声，请重录。";
      } else {
        if (!text.trim()) throw "未识别到英语，请重试或重录。";
        attempt.status = "ready";
        attempt.text = text;
      }
    } catch (error) {
      if (this.preview !== attempt) return;
      attempt.status = "error";
      attempt.text = String(error);
      if (error === disconnected) this.warn(error);
    }
    this.change();
  }

  confirmPreview() {
    const attempt = this.preview;
    if (this.recovery || attempt?.status !== "ready" || !attempt.id) return;
    attempt.status = "saving";
    this.player.remove("draft");
    this.change();
    const consent = this.data.settings.consent;
    const generation = this.generation;
    void this.writes
      .run(async () => {
        if (this.preview !== attempt) {
          await invoke("discard_preview", { id: attempt.id });
          return;
        }
        try {
          const m = await invoke<Message>("confirm_preview", {
            id: attempt.id,
            consent,
          });
          if (this.preview === attempt) this.recorder.cancel();
          if (generation === this.generation) this.submit(m, true);
          await this.refresh();
        } catch (error) {
          if (this.preview === attempt) {
            if (error === "任务已取消") {
              this.invalidatePreview();
              this.change();
            } else {
              attempt.status = "ready";
              this.warn(error);
            }
          } else await invoke("discard_preview", { id: attempt.id });
        }
      })
      .catch(this.warn);
  }

  private pending = new Set<string>();
  private revision = 0;
  private writes = new Serial();
  private chats = new Serial();
  private synthesis = new Serial();
  private generation = 0;
  constructor(private change: () => void) {}
  private invalidatePreview() {
    if (!this.preview) return;
    this.preview = {
      status: "error",
      text: "预览已失效，请先核对历史记录。需要时可用原音重试转写。",
    };
  }
  warn = (error: unknown) => {
    if (error === "任务已取消") return;
    if (error === disconnected) {
      this.invalidatePreview();
      if (!this.recovery) {
        this.recovery = "checking";
        void this.refresh();
      }
    }
    this.error = String(error);
    this.change();
  };
  async refresh() {
    const rev = ++this.revision;
    if (this.recovery === "failed") {
      this.recovery = "checking";
      this.error = disconnected;
      this.change();
    }
    try {
      const data = await invoke<Data>("snapshot");
      if (rev !== this.revision) return;
      data.messages.sort((a, b) => a.topic - b.topic);
      for (const reply of data.messages) {
        if (reply.parent && this.incoming.get(reply.parent)?.id === reply.id)
          this.incoming.delete(reply.parent);
        if (reply.errors.synthesize) this.stopReveal(reply.id);
      }
      this.data = data;
      this.ready = true;
      this.recovery = null;
      this.change();
    } catch (error) {
      if (rev !== this.revision) return;
      if (this.recovery) this.recovery = "failed";
      this.warn(error);
    }
  }
  busy(id: string, stage: Stage) {
    return this.pending.has(id + stage);
  }
  private async track<T>(
    id: string,
    stage: Stage,
    task: () => Promise<T>,
  ): Promise<T | undefined> {
    const key = id + stage;
    if (this.pending.has(key)) return;
    this.error = "";
    this.pending.add(key);
    this.change();
    try {
      return await task();
    } catch (e) {
      this.warn(e);
    } finally {
      await this.refresh();
      this.pending.delete(key);
      this.change();
    }
  }
  private run(m: Message, stage: Stage) {
    return this.track(m.id, stage, () =>
      invoke<Message>("process", { id: m.id, stage }),
    );
  }
  private speak(m: Message, autoplay = true) {
    const queue = this.synthesis;
    void this.track(m.id, "synthesize", () =>
      queue.run(async () => {
        await invoke("process", { id: m.id, stage: "synthesize" });
        if (
          autoplay &&
          queue === this.synthesis &&
          m.topic === this.data.settings.topic
        )
          this.player.enqueue(m.id, () => sound(m.id));
      }),
    );
  }
  private async prepare(m: Message) {
    if (m.voice && !m.detected) {
      const detected = await this.run(m, "detect");
      if (!detected) return;
      m = detected;
      if (m.consent && m.consent === this.data.settings.consent)
        void this.run(m, "soe");
    }
    if (m.voice && !m.text) {
      const transcript = await this.run(m, "transcribe");
      if (!transcript) return;
      m = transcript;
      void this.run(m, "analyze");
    }
    return m;
  }
  incoming = new Map<string, Message>();
  reveals = new Map<string, CharacterReveal>();

  private stopReveal(id: string) {
    this.reveals.get(id)?.cancel();
    this.reveals.delete(id);
  }
  clearReveals() {
    for (const reveal of this.reveals.values()) reveal.cancel();
    this.reveals.clear();
  }
  private muted = new Set<string>();

  private async streamChat(m: Message, currentTopic: boolean) {
    const queue = this.synthesis;
    const parts = new Segments();
    let id = "";
    let expected = 0;
    let closed = false;
    let failed = false;
    const active = () =>
      currentTopic &&
      queue === this.synthesis &&
      !this.muted.has(m.id) &&
      !this.muted.has(id);
    type Update = { id: string; delta: string } | { id: string; index: number };
    const accept = (event: Update) => {
      const replyId = event.id;
      if (closed || (id && replyId !== id)) return;
      if (!id) {
        id = replyId;
        this.pending.add(id + "synthesize");
        if (active()) {
          if (this.data.settings.english) {
            this.reveals.set(
              id,
              new CharacterReveal(this.change, () => this.stopReveal(id)),
            );
          }
          this.incoming.set(m.id, {
            ...m,
            id,
            role: "assistant",
            text: "",
            parent: m.id,
            voice: false,
            audio: false,
            report: null,
            scores: null,
            translation: null,
            errors: {},
          });
        }
      }
      if ("delta" in event) {
        const temp = this.incoming.get(m.id);
        if (temp && active()) {
          temp.text += event.delta;
          this.reveals.get(id)?.update(temp.text);
          this.change();
        }
        return;
      }
      const { index } = event;
      if (index !== expected) return;
      if (expected === 0 && active()) this.player.enqueueStream(id, parts);
      expected++;
      void queue.run(async () => {
        if (failed) return;
        try {
          const bytes = await invoke<ArrayBuffer>("sentence_audio", {
            id,
            index,
          });
          if (active() && !failed)
            parts.push(new Blob([bytes], { type: "audio/wav" }));
        } catch {
          failed = true;
          parts.finish();
        }
      });
    };
    try {
      const reply = await invoke<Message & { sentences: string[] }>(
        "stream_chat",
        {
          id: m.id,
          progress: new Channel(accept),
        },
      );
      // 命令返回与进度回调可能交错，以最终句单补齐缺失事件。
      reply.sentences.forEach((_, index) => accept({ id: reply.id, index }));
      this.reveals.get(reply.id)?.update(reply.text, true);
      closed = true;
      // 直到快照接管前保留同一气泡，避免展开状态和已显示的词被重置。
      if (this.incoming.has(m.id)) this.incoming.set(m.id, reply);
      void queue.run(async () => {
        parts.finish();
        try {
          await invoke("finish_audio", { id: reply.id, failed });
        } catch (error) {
          if (active()) this.warn(error);
        } finally {
          await this.refresh();
          this.pending.delete(reply.id + "synthesize");
          this.muted.delete(m.id);
          this.muted.delete(reply.id);
          this.change();
        }
      });
    } catch (error) {
      closed = true;
      failed = true;
      parts.finish();
      this.incoming.delete(m.id);
      if (id) {
        this.stopReveal(id);
        this.player.remove(id);
        this.pending.delete(id + "synthesize");
      }
      this.muted.delete(m.id);
      this.muted.delete(id);
      throw error;
    }
  }

  private submit(m: Message, confirmedVoice = false) {
    if (confirmedVoice) {
      void this.run(m, "analyze");
      if (m.consent && m.consent === this.data.settings.consent)
        void this.run(m, "soe");
    }
    const ready = this.prepare(m);
    const queue = this.chats;
    void this.track(m.id, "chat", () =>
      queue.run(async () => {
        const input = await ready;
        if (!input) return;
        await this.streamChat(
          m,
          queue === this.chats && m.topic === this.data.settings.topic,
        );
      }),
    );
  }
  send(text: string, restore?: () => void) {
    const generation = this.generation;
    void this.writes
      .run(async () => {
        if (generation !== this.generation) return;
        if (this.recovery) {
          restore?.();
          return;
        }
        const m = await invoke<Message>("add", { text });
        if (generation === this.generation) this.submit(m);
        await this.refresh();
      })
      .catch((e) => {
        if (generation === this.generation) restore?.();
        this.warn(e);
      });
  }
  retry(m: Message, stage: Stage) {
    if (this.busy(m.id, stage)) return;
    if (
      ["chat", "soe", "analyze", "translate"].includes(stage) &&
      !window.confirm(cost)
    )
      return;
    if (stage === "chat" || stage === "detect" || stage === "transcribe")
      this.submit(m);
    else if (stage === "synthesize") this.speak(m, !m.parent);
    else void this.run(m, stage);
  }
  translate(m: Message) {
    void this.run(m, "translate");
  }
  private reset() {
    this.chats = new Serial();
    this.synthesis = new Serial();
    this.clearReveals();
    this.incoming.clear();
    this.player.reset();
    this.recorder.cancel();
  }
  async configure(action: string, value = "", secretId = "") {
    const apply = async () => {
      try {
        const greeting = await invoke<Message | null>("configure", {
          action,
          value,
          secretId,
        });
        if (action === "topic") this.reset();
        if (action === "english" && value === "false") this.clearReveals();
        if (greeting) this.speak(greeting);
      } finally {
        await this.refresh();
      }
    };
    if (action === "topic") await this.writes.run(apply);
    else await apply();
  }
  remove(id: string | null) {
    this.error = "";
    if (id) {
      this.stopReveal(id);
      if (this.busy(id, "chat") || this.busy(id, "synthesize"))
        this.muted.add(id);
      const pending = this.incoming.get(id);
      if (pending) {
        this.stopReveal(pending.id);
        this.player.remove(pending.id);
        this.incoming.delete(id);
        this.change();
      }
      for (const reply of this.data.messages)
        if (reply.parent === id) {
          this.player.remove(reply.id);
          if (this.busy(reply.id, "synthesize")) this.muted.add(reply.id);
        }
      this.player.remove(id);
      this.player.remove("example" + id);
    } else {
      this.generation++;
      this.reset();
    }
    void this.writes
      .run(async () => {
        try {
          await invoke("remove", { id });
        } finally {
          await this.refresh();
        }
      })
      .catch((e) => this.warn(e));
  }
}
