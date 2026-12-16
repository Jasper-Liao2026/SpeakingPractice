// 从项目根目录运行 node scripts/benchmark-reply.cjs [结果.json]。
// 用固定的句子到达时间隔离网络波动，时间均相对于该轮的模拟发送，单位毫秒。
const { chromium } = require("@playwright/test");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { setTimeout: delay } = require("node:timers/promises");
const root = path.resolve(__dirname, "../src-tauri/speech");
const output =
  process.argv[2] ||
  path.join(os.tmpdir(), "speaking-reply-" + Date.now() + ".json");
const samples = [
  {
    name: "A",
    sentences: [
      "That sounds great!",
      "I went there last summer.",
      "What did you like most about it?",
    ],
    at: [250, 620, 1100],
  },
  {
    name: "B",
    sentences: ["Wow!", "I love hiking in the mountains."],
    at: [250, 1600],
  },
  { name: "C", sentences: ["That sounds great!"], at: [250] },
];

function startWorker() {
  const child = spawn(
    path.join(root, "node.exe"),
    ["speech-worker.cjs", "tts"],
    { cwd: root, windowsHide: true, stdio: ["pipe", "pipe", "inherit"] },
  );
  const chunks = child.stdout[Symbol.asyncIterator]();
  async function generate(text) {
    const input = Buffer.from(text);
    const header = Buffer.alloc(4);
    header.writeUInt32LE(input.length);
    child.stdin.write(Buffer.concat([header, input]));
    const parts = [];
    let length = 0;
    let expected;
    while (expected === undefined || length < expected) {
      const { value, done } = await chunks.next();
      if (done) throw Error("本机语音进程异常退出");
      parts.push(value);
      length += value.length;
      if (expected === undefined && length >= 4)
        expected = Buffer.concat(parts).readUInt32LE() + 4;
    }
    const wav = Buffer.concat(parts).subarray(4);
    if (
      length !== expected ||
      wav.toString("ascii", 0, 4) !== "RIFF" ||
      wav.length <= 44
    )
      throw Error("无效音频");
    return {
      duration: (1000 * (wav.length - 44)) / wav.readUInt32LE(28),
      base64: wav.toString("base64"),
    };
  }
  return { generate, child };
}

// 在同一浏览器时钟上采集发送、片段就绪、播放开始和结束。两种方式共用同一播放逻辑。
async function replay({ sample, mode }) {
  const start = performance.now();
  const time = () => Math.round(performance.now() - start);
  const arrivals = sample.at.map(
    (ms) => new Promise((resolve) => setTimeout(() => resolve(time()), ms)),
  );
  const segments = [];
  const texts =
    mode === "whole" ? [sample.sentences.join(" ")] : sample.sentences;
  let playback = Promise.resolve();
  for (const [index, text] of texts.entries()) {
    const arrived =
      await arrivals[mode === "whole" ? arrivals.length - 1 : index];
    const requested = time();
    const { duration, base64, compute } = await window.synthesize(text);
    const ready = time();
    const entry = {
      arrived,
      requested,
      ready,
      compute,
      duration: Math.round(duration),
      rtf: Number((compute / duration).toFixed(3)),
    };
    segments.push(entry);
    playback = playback.then(async () => {
      const audio = new Audio();
      audio.muted = true;
      audio.src = "data:audio/wav;base64," + base64;
      await new Promise((resolve, reject) => {
        audio.onplaying = () => {
          entry.playing ??= time();
        };
        audio.onended = () => {
          entry.ended = time();
          resolve();
        };
        audio.onerror = () => reject(Error("播放失败"));
        audio.play().catch(reject);
      });
      if (index) {
        const end = segments[index - 1].ended;
        entry.wait = Math.max(0, ready - end);
        entry.gap = entry.playing - end;
      }
    });
  }
  await playback;
  return {
    arrivals: await Promise.all(arrivals),
    first: segments[0].playing,
    segments,
  };
}

async function main() {
  const browser = await chromium.launch({
    channel: "msedge",
    args: ["--mute-audio"],
  });
  const results = {
    platform: os.type() + " " + os.release(),
    cpu: os.cpus()[0].model,
    memoryGiB: Math.round(os.totalmem() / 2 ** 30),
    edge: browser.version(),
    model: "Kokoro v1.0 INT8 af_heart CPU 4 threads",
    samples,
    runs: [],
  };
  let worker;
  console.log(output);
  try {
    const page = await browser.newPage({ offline: true });
    await page.exposeFunction("synthesize", async (text) => {
      const start = performance.now();
      worker ??= startWorker();
      const wav = await worker.generate(text);
      return { ...wav, compute: Math.round(performance.now() - start) };
    });
    for (const sample of samples) {
      for (const mode of ["whole", "split"]) {
        for (let i = 0; i < 4; i++) {
          const controller = new AbortController();
          const timeout = delay(90000, null, {
            signal: controller.signal,
          }).then(() => {
            throw Error("语音测试超时");
          });
          const run = await Promise.race([
            page.evaluate(replay, { sample, mode }),
            timeout,
          ]).finally(() => controller.abort());
          results.runs.push({ sample: sample.name, mode, round: i, ...run });
          fs.writeFileSync(output, JSON.stringify(results, null, 2));
          console.log(
            sample.name,
            mode,
            i,
            run.first,
            run.segments.map((x) => x.wait ?? 0),
          );
        }
        const closed = once(worker.child, "close");
        worker.child.stdin.end();
        await closed;
        worker = undefined;
      }
    }
  } finally {
    worker?.child.kill();
    await browser.close();
  }
}
main().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
