import workletUrl from "./pcm-worklet.js?url&no-inline";

const rate = 16000;
const limit = 60;

export type RecordState = {
  mode: "idle" | "request" | "recording" | "preview";
  seconds: number;
  draft?: Blob;
};

function wav(samples: Float32Array) {
  const data = new DataView(new ArrayBuffer(44 + samples.length * 2));
  function label(offset: number, text: string) {
    for (let i = 0; i < text.length; i++)
      data.setUint8(offset + i, text.charCodeAt(i));
  }
  label(0, "RIFF");
  data.setUint32(4, data.byteLength - 8, true);
  label(8, "WAVEfmt ");
  data.setUint32(16, 16, true);
  data.setUint16(20, 1, true);
  data.setUint16(22, 1, true);
  data.setUint32(24, rate, true);
  data.setUint32(28, rate * 2, true);
  data.setUint16(32, 2, true);
  data.setUint16(34, 16, true);
  label(36, "data");
  data.setUint32(40, data.byteLength - 44, true);
  samples.forEach((sample, i) => {
    const value = Math.max(-1, Math.min(1, sample));
    data.setInt16(
      44 + i * 2,
      Math.round(value * (value < 0 ? 32768 : 32767)),
      true,
    );
  });
  return new Blob([data.buffer], { type: "audio/wav" });
}

type Capture = {
  shortcut: boolean;
  stream?: MediaStream;
  context?: AudioContext;
  node?: AudioWorkletNode;
  timer?: number;
  started: number;
  samples: Float32Array;
  count: number;
};

export class Recorder {
  private capture?: Capture;
  private state: RecordState = { mode: "idle", seconds: 0 };
  private disposed = false;

  constructor(
    private change: (state: RecordState) => void,
    private error: (message: string) => void,
    private block: (recording: boolean) => void,
  ) {
    window.addEventListener("blur", this.blur);
    window.addEventListener("pagehide", this.leave);
  }

  private set(state: RecordState) {
    this.state = state;
    this.change(state);
  }

  private blur = () => {
    if (this.capture) this.cancel();
  };

  private leave = () => this.cancel();

  private interrupted(capture: Capture) {
    if (this.capture !== capture) return;
    this.cancel();
    this.error("麦克风已中断，请检查设备后重新录制。");
  }

  start(shortcut: boolean) {
    if (this.disposed || this.state.mode !== "idle") return;
    const capture: Capture = {
      shortcut,
      started: 0,
      samples: new Float32Array(rate * limit),
      count: 0,
    };
    this.capture = capture;
    this.block(true);
    this.set({ mode: "request", seconds: 0 });
    void this.open(capture);
  }

  private async open(capture: Capture) {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1 },
      });
      if (this.capture !== capture) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      capture.stream = stream;
      const track = stream.getAudioTracks()[0];
      const interrupted = () => this.interrupted(capture);
      if (!track || track.readyState === "ended" || track.muted)
        return interrupted();
      track.onended = interrupted;
      track.onmute = interrupted;
      const context = new AudioContext({ sampleRate: rate });
      capture.context = context;
      await Promise.all([
        context.audioWorklet.addModule(workletUrl),
        context.resume(),
      ]);
      if (this.capture !== capture) return;
      const node = new AudioWorkletNode(context, "pcm-capture", {
        channelCount: 1,
        channelCountMode: "explicit",
        numberOfOutputs: 0,
      });
      capture.node = node;
      node.onprocessorerror = interrupted;
      node.port.onmessage = ({ data }: MessageEvent<Float32Array>) => {
        if (this.capture !== capture) return;
        const piece = data.subarray(0, capture.samples.length - capture.count);
        capture.samples.set(piece, capture.count);
        capture.count += piece.length;
        if (capture.count === capture.samples.length) this.stop();
      };
      context.createMediaStreamSource(stream).connect(node);
      capture.started = performance.now();
      this.set({ mode: "recording", seconds: 0 });
      capture.timer = window.setInterval(() => {
        if (this.capture !== capture) return;
        const seconds = Math.floor(
          (performance.now() - capture.started) / 1000,
        );
        if (seconds >= limit) this.stop();
        else if (seconds !== this.state.seconds)
          this.set({ mode: "recording", seconds });
      }, 100);
    } catch (reason) {
      if (this.capture !== capture) return;
      this.cancel();
      const denied =
        reason instanceof DOMException && reason.name === "NotAllowedError";
      this.error(
        denied
          ? "请在 Windows 设置 → 隐私和安全性 → 麦克风中允许桌面应用访问，并重新授权。也可以继续打字。"
          : "无法开始录音，请检查麦克风连接和权限，然后重试。",
      );
    }
  }

  private close() {
    const capture = this.capture;
    if (!capture) return;
    this.capture = undefined;
    window.clearInterval(capture.timer);
    capture.stream?.getTracks().forEach((track) => {
      track.onended = null;
      track.onmute = null;
      track.stop();
    });
    capture.node?.port.close();
    void capture.context?.close();
    this.block(false);
  }

  stop() {
    const capture = this.capture;
    if (!capture) return;
    if (this.state.mode === "request") return this.cancel();
    const track = capture.stream?.getAudioTracks()[0];
    if (track?.readyState !== "live" || track.muted)
      return this.interrupted(capture);
    this.close();
    if (!capture.count) {
      this.cancel();
      this.error("没有收到录音，请检查麦克风后重录。");
      return;
    }
    const elapsed = performance.now() - capture.started;
    const seconds =
      elapsed >= limit * 1000 ? limit : Math.ceil(capture.count / rate);
    const draft = wav(capture.samples.subarray(0, capture.count));
    this.set({ mode: "preview", seconds, draft });
  }

  release() {
    const capture = this.capture;
    if (!capture?.shortcut) return;
    if (this.state.mode === "request") return this.cancel();
    this.stop();
  }

  cancel() {
    this.close();
    this.set({ mode: "idle", seconds: 0 });
  }

  dispose() {
    this.disposed = true;
    this.cancel();
    window.removeEventListener("blur", this.blur);
    window.removeEventListener("pagehide", this.leave);
  }
}

type Sound = { id: string; load: () => Promise<Blob>; stream?: Segments };

// 一个自动播放项占住队首，句间等待也沿用相同的暂停与打断状态。
export class Segments {
  private ready: Blob[] = [];
  private wake?: () => void;
  private ended = false;
  push(part: Blob) {
    if (this.ended) return;
    this.ready.push(part);
    this.wake?.();
  }
  finish() {
    this.ended = true;
    this.wake?.();
  }
  async take() {
    if (!this.ready.length && !this.ended)
      await new Promise<void>((resolve) => {
        this.wake = resolve;
      });
    this.wake = undefined;
    return this.ready.shift();
  }
}
type Playback = Sound & {
  audio?: HTMLAudioElement;
  automatic: boolean;
  started: boolean;
  paused: boolean;
};

export class Player {
  private queue: Sound[] = [];
  private current?: Playback;
  private recording = false;
  private hidden = false;

  constructor(
    private change: (id: string | null) => void,
    private error: (message: string) => void,
  ) {}

  enqueue(id: string, load: Sound["load"]) {
    if (this.current?.id === id || this.queue.some((item) => item.id === id))
      return;
    this.queue.push({ id, load });
    this.next();
  }

  enqueueStream(id: string, stream: Segments) {
    this.queue.push({ id, stream, load: async () => new Blob() });
    this.next();
  }

  toggleStream(id: string) {
    const item = this.current;
    if (!item?.stream || item.id !== id) return;
    item.paused = !item.paused;
    if (item.paused) item.audio?.pause();
    else this.resume(item);
    this.change(
      item.paused ? null : item.audio && !item.audio.paused ? id : null,
    );
  }

  streamState(id: string) {
    const item = this.current;
    return item?.stream && item.id === id && item.started
      ? item.paused
        ? "继续"
        : "暂停"
      : null;
  }

  private next() {
    if (this.current || this.recording || this.hidden) return;
    const sound = this.queue.shift();
    if (sound) void this.open(sound, true, 1);
  }

  play(id: string, load: Sound["load"], rate?: number) {
    if (this.recording || this.hidden) return;
    const item = this.current;
    if (
      item?.id === id &&
      (item.audio || item.stream) &&
      (rate === undefined || item.audio?.playbackRate === rate)
    ) {
      item.paused = !item.paused;
      if (item.paused) item.audio?.pause();
      else this.resume(item);
      return;
    }
    this.queue = this.queue.filter((sound) => sound.id !== id);
    this.stop();
    void this.open({ id, load }, false, rate ?? 1);
  }

  private async open(sound: Sound, automatic: boolean, rate: number) {
    const item: Playback = {
      ...sound,
      automatic,
      started: false,
      paused: false,
    };
    this.current = item;
    await this.advance(item, rate);
  }
  private async advance(item: Playback, rate: number) {
    try {
      const blob = item.stream ? await item.stream.take() : await item.load();
      if (!blob && this.current === item) {
        this.stop();
        this.next();
        return;
      }
      if (this.current !== item || !blob) return;
      const audio = new Audio();
      item.audio = audio;
      audio.onplaying = () => {
        if (this.current !== item || item.audio !== audio || audio.paused)
          return;
        if (this.recording || this.hidden || item.paused) {
          audio.pause();
          return;
        }
        item.started = true;
        this.change(item.id);
      };
      audio.onpause = audio.onwaiting = () => {
        if (this.current === item && item.audio === audio) this.change(null);
      };
      audio.onended = () => {
        if (this.current !== item || item.audio !== audio) return;
        if (item.stream) {
          URL.revokeObjectURL(audio.src);
          item.audio = undefined;
          this.change(null);
          void this.advance(item, rate);
        } else {
          this.stop();
          this.next();
        }
      };
      audio.onerror = () => this.failed(item);
      audio.src = URL.createObjectURL(blob);
      audio.playbackRate = rate;
      this.resume(item);
    } catch {
      this.failed(item);
    }
  }

  private resume(item: Playback) {
    if (this.hidden || this.recording || item.paused) return;
    void item.audio?.play().catch((reason) => {
      if (reason instanceof DOMException && reason.name === "AbortError")
        return;
      this.failed(item);
    });
  }

  private failed(item: Playback) {
    if (this.current !== item) return;
    this.stop();
    this.error("音频播放失败，请检查播放设备后重试。");
    this.next();
  }

  private stop() {
    const item = this.current;
    if (!item) return;
    this.current = undefined;
    if (item.audio) {
      item.audio.pause();
      URL.revokeObjectURL(item.audio.src);
      item.audio.removeAttribute("src");
      item.audio.load();
    }
    this.change(null);
  }

  block(recording: boolean) {
    this.recording = recording;
    if (recording) {
      const item = this.current;
      if (item?.stream && !item.started) {
        item.audio?.pause();
        return;
      }
      if (item?.automatic && !item.started)
        this.queue.unshift({ id: item.id, load: item.load });
      this.stop();
    } else if (this.current) this.resume(this.current);
    else this.next();
  }

  minimize(hidden: boolean) {
    if (this.hidden === hidden) return;
    this.hidden = hidden;
    if (hidden) this.current?.audio?.pause();
    else if (this.current) this.resume(this.current);
    else this.next();
  }

  remove(id: string) {
    this.queue = this.queue.filter((sound) => sound.id !== id);
    if (this.current?.id === id) this.stop();
    this.next();
  }

  reset() {
    this.queue = [];
    this.stop();
  }
}
