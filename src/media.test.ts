import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Player, Segments, Recorder, type RecordState } from "./media";

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("录音", () => {
  let recorder: Recorder;
  let state: RecordState;
  let input: (chunk: Float32Array) => void;
  const track = {
    readyState: "live",
    muted: false,
    onmute: null as (() => void) | null,
    stop: vi.fn(),
    onended: null as (() => void) | null,
  };
  const stream = { getTracks: () => [track], getAudioTracks: () => [track] };
  const getUserMedia = vi.fn(async () => stream);
  const error = vi.fn();
  const block = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
    track.readyState = "live";
    track.muted = false;
    vi.useFakeTimers();
    vi.stubGlobal(
      "window",
      Object.assign(new EventTarget(), { setInterval, clearInterval }),
    );
    vi.stubGlobal("navigator", { mediaDevices: { getUserMedia } });
    vi.stubGlobal(
      "AudioContext",
      class {
        audioWorklet = { addModule: vi.fn() };
        resume = vi.fn();
        close = vi.fn();
        createMediaStreamSource = () => ({ connect: vi.fn() });
      },
    );
    vi.stubGlobal(
      "AudioWorkletNode",
      class {
        port = {
          onmessage: vi.fn<(event: { data: Float32Array }) => void>(),
          close: vi.fn(),
        };
        constructor() {
          input = (data) => this.port.onmessage({ data });
        }
      },
    );
    recorder = new Recorder(
      (value) => {
        state = value;
      },
      error,
      block,
    );
  });

  afterEach(() => recorder.dispose());

  async function start(shortcut = true) {
    recorder.start(shortcut);
    await vi.advanceTimersByTimeAsync(0);
    expect(state.mode).toBe("recording");
    input(new Float32Array([-1, 0, 1]));
  }

  it("首次主动录音才申请权限，拒绝后可以重录", async () => {
    expect(getUserMedia).not.toHaveBeenCalled();
    getUserMedia.mockRejectedValueOnce(
      new DOMException("denied", "NotAllowedError"),
    );
    recorder.start(false);
    await vi.advanceTimersByTimeAsync(0);
    expect(error).toHaveBeenCalledWith(expect.stringContaining("Windows 设置"));
    expect(block).toHaveBeenLastCalledWith(false);
    await start(false);
  });

  it("松开空格后迟到的授权立刻释放，不会误发", async () => {
    const pending = deferred<typeof stream>();
    getUserMedia.mockReturnValueOnce(pending.promise);
    recorder.start(true);
    recorder.release();
    pending.resolve(stream);
    await vi.advanceTimersByTimeAsync(0);
    expect(track.stop).toHaveBeenCalledOnce();
    expect(state.mode).toBe("idle");
  });

  it("点击停录保留标准 WAV，丢弃即清除", async () => {
    await start(false);
    recorder.release();
    expect(state.mode).toBe("recording");
    recorder.stop();
    expect(track.stop).toHaveBeenCalledOnce();
    expect(state.mode).toBe("preview");
    const bytes = new DataView(await state.draft!.arrayBuffer());
    expect(bytes.byteLength).toBe(50);
    expect(bytes.getUint16(22, true)).toBe(1);
    expect(bytes.getUint32(24, true)).toBe(16000);
    expect(bytes.getUint16(34, true)).toBe(16);
    expect(bytes.getUint32(40, true)).toBe(6);
    expect(bytes.getInt16(44, true)).toBe(-32768);
    expect(bytes.getInt16(48, true)).toBe(32767);
    recorder.cancel();
    expect(state.draft).toBeUndefined();
  });

  it("松开只进预览，失焦、取消、设备中断或关闭页面时丢弃", async () => {
    await start();
    recorder.release();
    recorder.release();
    expect(state.mode).toBe("preview");
    recorder.cancel();
    for (const interrupt of [
      () => window.dispatchEvent(new Event("blur")),
      () => window.dispatchEvent(new Event("pagehide")),
      () => recorder.cancel(),
      () => track.onended?.(),
    ]) {
      await start();
      interrupt();
      recorder.release();
      expect(state.mode).toBe("idle");
    }
    expect(track.stop).toHaveBeenCalledTimes(5);
    expect(error).toHaveBeenCalledOnce();
  });

  it("松键前音轨刚结束，迟到的 ended 事件不应导致误发", async () => {
    await start();
    track.readyState = "ended";
    recorder.release();
    expect(state.mode).toBe("idle");
    expect(error).toHaveBeenCalledOnce();
  });

  it.each([false, true])(
    "麦克风中断但音轨仍是 live 时丢弃草稿，松键前已收到 mute 事件 %s",
    async (eventArrived) => {
      await start();
      track.muted = true;
      if (eventArrived) {
        track.onmute?.();
        expect(state.mode).toBe("idle");
      }
      recorder.release();
      expect(state.mode).toBe("idle");
      expect(state.draft).toBeUndefined();
      expect(track.stop).toHaveBeenCalledOnce();
      expect(track.onmute).toBeNull();
      expect(track.onended).toBeNull();
      expect(error).toHaveBeenCalledOnce();
      expect(block).toHaveBeenLastCalledWith(false);
    },
  );

  it.each([false, true])(
    "两种录音方式到时均停在预览，快捷模式 %s",
    async (shortcut) => {
      await start(shortcut);
      vi.advanceTimersByTime(55000);
      expect(state.seconds).toBe(55);
      vi.advanceTimersByTime(5000);
      recorder.release();
      expect(state.mode).toBe("preview");
      expect(state.seconds).toBe(60);
      expect(track.stop).toHaveBeenCalledOnce();
    },
  );

  it("计时器延迟时也限制总采样数", async () => {
    await start();
    input(new Float32Array(16000 * 61));
    recorder.release();
    expect(state.draft?.size).toBe(44 + 16000 * 60 * 2);
  });
});

class FakeAudio {
  src = "";
  playbackRate = 1;
  paused = true;
  onplaying?: () => void;
  onpause?: () => void;
  onended?: () => void;
  play = vi.fn(async () => {
    this.paused = false;
    this.onplaying?.();
  });
  pause = vi.fn(() => {
    this.paused = true;
    this.onpause?.();
  });
  removeAttribute = vi.fn();
  load = vi.fn();
}

describe("单播放器", () => {
  let player: Player;
  let audios: FakeAudio[];
  const change = vi.fn();
  const error = vi.fn();
  const load = vi.fn(async () => new Blob(["hello"]));

  beforeEach(() => {
    vi.clearAllMocks();
    audios = [];
    vi.stubGlobal(
      "Audio",
      class extends FakeAudio {
        constructor() {
          super();
          audios.push(this);
        }
      },
    );
    player = new Player(change, error);
  });

  afterEach(() => player.reset());

  it("刚调用 play 但尚未收到 playing 时，录音先暂停，录完才起播", async () => {
    const instances: FakeAudio[] = [];
    vi.stubGlobal(
      "Audio",
      class extends FakeAudio {
        constructor() {
          super();
          instances.push(this);
          this.play.mockImplementation(async () => {
            this.paused = false;
          });
        }
      },
    );
    const parts = new Segments();
    player.enqueueStream("a", parts);
    parts.push(new Blob(["audio"]));
    await vi.waitFor(() => expect(instances[0].play).toHaveBeenCalledOnce());
    const pending = instances[0];
    player.block(true);
    expect(pending.paused).toBe(true);
    pending.paused = false;
    pending.onplaying?.();
    expect(pending.paused).toBe(true);
    expect(change).not.toHaveBeenCalledWith("a");
    player.block(false);
    pending.onplaying?.();
    expect(change).toHaveBeenLastCalledWith("a");
  });

  it("句间等待占住队首，录音打断后余句不再续播", async () => {
    const stream = new Segments();
    player.enqueueStream("a", stream);
    player.enqueue("b", load);
    stream.push(new Blob(["first"]));
    await vi.waitFor(() => expect(audios).toHaveLength(1));
    audios[0].onended?.();
    await Promise.resolve();
    expect(audios).toHaveLength(1);
    player.block(true);
    stream.push(new Blob(["second"]));
    stream.finish();
    player.block(false);
    await vi.waitFor(() => expect(change).toHaveBeenLastCalledWith("b"));
    expect(audios).toHaveLength(2);
  });

  it("分句暂停与最小化、删除后忽略迟到片段", async () => {
    const stream = new Segments();
    player.enqueueStream("a", stream);
    stream.push(new Blob(["first"]));
    await vi.waitFor(() => expect(audios).toHaveLength(1));
    player.toggleStream("a");
    player.minimize(true);
    player.minimize(false);
    expect(audios[0].paused).toBe(true);
    player.toggleStream("a");
    expect(audios[0].paused).toBe(false);
    audios[0].onended?.();
    player.remove("a");
    stream.push(new Blob(["late"]));
    stream.finish();
    await Promise.resolve();
    await Promise.resolve();
    expect(audios).toHaveLength(1);
  });

  it("录音打断当前段，待播放回复依次恢复，最小化时不外放", async () => {
    player.enqueue("a", load);
    await Promise.resolve();
    expect(change).toHaveBeenLastCalledWith("a");
    player.block(true);
    expect(audios[0].paused).toBe(true);
    player.enqueue("b", load);
    player.enqueue("c", load);
    player.minimize(true);
    player.block(false);
    expect(load).toHaveBeenCalledOnce();
    player.minimize(false);
    await Promise.resolve();
    expect(change).toHaveBeenLastCalledWith("b");
    audios[1].onended?.();
    await Promise.resolve();
    expect(change).toHaveBeenLastCalledWith("c");
  });

  it("删除和重置让迟到的加载结果失效", async () => {
    const pending = deferred<Blob>();
    player.enqueue("a", () => pending.promise);
    player.enqueue("b", load);
    player.remove("a");
    await Promise.resolve();
    expect(change).toHaveBeenLastCalledWith("b");
    player.play("c", () => pending.promise);
    player.reset();
    pending.resolve(new Blob());
    await Promise.resolve();
    expect(audios).toHaveLength(1);
    expect(audios[0].paused).toBe(true);
  });

  it("慢放时主播放键暂停或继续同一音频，不重新加载或变速", async () => {
    player.play("a", load, 0.75);
    await Promise.resolve();
    player.play("a", load);
    await Promise.resolve();
    expect(change).toHaveBeenLastCalledWith(null);
    expect(audios).toHaveLength(1);
    expect(audios[0].paused).toBe(true);
    player.play("a", load);
    expect(audios[0].paused).toBe(false);
    expect(audios[0].playbackRate).toBe(0.75);
    expect(load).toHaveBeenCalledOnce();
  });

  it("手动暂停不会因恢复窗口而自动播放，慢放只影响一条", async () => {
    player.play("a", load, 0.75);
    await Promise.resolve();
    expect(audios[0].playbackRate).toBe(0.75);
    player.play("a", load, 0.75);
    player.minimize(true);
    player.minimize(false);
    expect(audios[0].paused).toBe(true);
    player.play("a", load, 0.75);
    expect(audios[0].paused).toBe(false);
    player.play("b", load);
    await Promise.resolve();
    expect(audios[0].paused).toBe(true);
    expect(audios[1].playbackRate).toBe(1);
  });

  it("录音期间加载完成的回复等待恢复，加载失败继续下一条", async () => {
    const pending = deferred<Blob>();
    const first = vi.fn(() => pending.promise);
    player.enqueue("a", first);
    player.block(true);
    pending.resolve(new Blob());
    await Promise.resolve();
    expect(audios).toHaveLength(0);
    player.block(false);
    await Promise.resolve();
    expect(change).toHaveBeenLastCalledWith("a");
    player.enqueue("b", async () => {
      throw new Error();
    });
    player.enqueue("c", load);
    audios[0].onended?.();
    await Promise.resolve();
    await Promise.resolve();
    expect(error).toHaveBeenCalledOnce();
    expect(change).toHaveBeenLastCalledWith("c");
  });
});
