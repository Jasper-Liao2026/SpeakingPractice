import { invoke } from "@tauri-apps/api/core";
import { Player, Recorder, type RecordState } from "./media";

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
export class Session {
  data: Data = {
    messages: [],
    settings: { topic: 1, level: "B1", english: false, consent: null },
    deepseek: false,
    soe: false,
    pendingCleanup: false,
  };
  ready = false;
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
      if (!record.draft) this.player.remove("draft");
      this.recording = record;
      this.change();
    },
    (blob) => this.send("", blob),
    (e) => this.warn(e),
    (blocked) => this.player.block(blocked),
  );
  private pending = new Set<string>();
  private revision = 0;
  private writes = new Serial();
  private chats = new Serial();
  private synthesis = new Serial();
  private generation = 0;
  constructor(private change: () => void) {}
  warn = (error: unknown) => {
    if (error === "任务已取消") return;
    this.error = String(error);
    this.change();
  };
  async refresh() {
    const rev = ++this.revision;
    try {
      const data = await invoke<Data>("snapshot");
      if (rev !== this.revision) return;
      data.messages.sort((a, b) => a.topic - b.topic);
      this.data = data;
      this.ready = true;
      this.change();
    } catch (error) {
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
  private speak(m: Message) {
    const queue = this.synthesis;
    void this.track(m.id, "synthesize", () =>
      queue.run(async () => {
        await invoke("process", { id: m.id, stage: "synthesize" });
        if (queue === this.synthesis && m.topic === this.data.settings.topic)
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
  private submit(m: Message) {
    const ready = this.prepare(m);
    const queue = this.chats;
    void this.track(m.id, "chat", () =>
      queue.run(async () => {
        const input = await ready;
        if (!input) return;
        const reply = await invoke<Message>("process", {
          id: m.id,
          stage: "chat",
        });
        if (queue === this.chats && m.topic === this.data.settings.topic)
          this.speak(reply);
        else void this.run(reply, "synthesize");
      }),
    );
  }
  send(text: string, blob?: Blob, restore?: () => void) {
    const consent = this.data.settings.consent;
    const generation = this.generation;
    void this.writes
      .run(async () => {
        const wav = blob
          ? Array.from(new Uint8Array(await blob.arrayBuffer()))
          : null;
        if (generation !== this.generation) return;
        const m = await invoke<Message>("add", { text, wav, consent });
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
    else if (stage === "synthesize") this.speak(m);
    else void this.run(m, stage);
  }
  translate(m: Message) {
    void this.run(m, "translate");
  }
  private reset() {
    this.chats = new Serial();
    this.synthesis = new Serial();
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
