// node scripts/benchmark-reply.cjs [--backend node|python] [--candidate <宿主 exe 绝对路径>] [--smoke] [结果.json]
// 用固定的句子到达时间隔离网络波动，时间均相对于该轮的模拟发送，单位毫秒。
const { chromium } = require("@playwright/test");
const { execFileSync, spawn } = require("node:child_process");
const { createHash } = require("node:crypto");
const { parseArgs } = require("node:util");
const { once } = require("node:events");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { setTimeout: delay } = require("node:timers/promises");
const { values, positionals } = parseArgs({
  options: {
    backend: { type: "string" },
    candidate: { type: "string" },
    smoke: { type: "boolean", default: false },
  },
  allowPositionals: true,
});
const backend = values.backend ?? (values.candidate ? "python" : "node");
const frozen = backend === "python";
if (
  positionals.length > 1 ||
  (frozen
    ? !values.candidate || !path.isAbsolute(values.candidate)
    : backend !== "node" || values.candidate !== undefined)
)
  throw Error(
    "请选择 --backend node 或 --backend python --candidate <宿主 exe 绝对路径>",
  );
const bundle = frozen && path.join(path.dirname(values.candidate), "backend");
const root = frozen
  ? path.join(bundle, "speech")
  : path.resolve(__dirname, "../src-tauri/speech");
const executable = frozen
  ? path.join(bundle, "sp-backend.exe")
  : path.join(root, "node.exe");
const output =
  positionals[0] ||
  path.join(os.tmpdir(), "speaking-reply-" + Date.now() + ".json");
const sha256 = (file) =>
  createHash("sha256").update(fs.readFileSync(file)).digest("hex");

function runtimeInfo() {
  const info = {
    backend,
    executable: path.basename(executable),
    sha256: sha256(executable),
    modelSha256: sha256(path.join(root, "model.int8.onnx")),
  };
  if (frozen) {
    if (!fs.readFileSync(values.candidate).includes("candidate-test-1"))
      throw Error("未识别候选宿主");
    const manifest = JSON.parse(
      fs.readFileSync(path.join(bundle, "manifest.json"), "utf8"),
    );
    if (!manifest.python || !manifest["sherpa-onnx"])
      throw Error("候选运行时清单缺少版本");
    if (
      manifest.files?.["sp-backend.exe"] !== info.sha256 ||
      manifest.files?.["speech/model.int8.onnx"] !== info.modelSha256
    )
      throw Error("候选语音进程或模型与清单不符");
    return {
      ...info,
      version: manifest.python,
      sherpa: manifest["sherpa-onnx"],
    };
  }
  return {
    ...info,
    version: execFileSync(executable, ["--version"], {
      windowsHide: true,
      encoding: "utf8",
    }).trim(),
    sherpa: JSON.parse(
      fs.readFileSync(path.join(root, "sherpa-onnx-node/package.json"), "utf8"),
    ).version,
  };
}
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
    executable,
    frozen ? ["--worker", "tts"] : ["speech-worker.cjs", "tts"],
    {
      cwd: root,
      windowsHide: true,
      stdio: ["pipe", "pipe", "inherit"],
      env: {
        SystemRoot: process.env.SystemRoot,
        TEMP: process.env.TEMP,
        TMP: process.env.TMP,
        PATH: path.join(process.env.SystemRoot, "System32"),
      },
    },
  );
  const chunks = child.stdout[Symbol.asyncIterator]();
  let request = 0;
  async function generate(text) {
    const input = Buffer.from(text);
    const header = Buffer.alloc(frozen ? 8 : 4);
    if (frozen) header.writeUInt32LE(++request);
    header.writeUInt32LE(input.length, header.length - 4);
    child.stdin.write(Buffer.concat([header, input]));
    const parts = [];
    let length = 0;
    let expected;
    while (expected === undefined || length < expected) {
      const { value, done } = await chunks.next();
      if (done) throw Error("本机语音进程异常退出");
      parts.push(value);
      length += value.length;
      if (expected === undefined && length >= header.length) {
        const bytes = Buffer.concat(parts);
        if (frozen && bytes.readUInt32LE() !== request)
          throw Error("合成响应序号错误");
        const size = bytes.readUInt32LE(header.length - 4);
        if (size > 32 << 20) throw Error("合成响应长度错误");
        expected = size + header.length;
      }
    }
    const wav = Buffer.concat(parts).subarray(header.length);
    if (
      length !== expected ||
      wav.toString("ascii", 0, 4) !== "RIFF" ||
      wav.length <= 44 ||
      wav.readUInt32LE(24) !== 24000 ||
      wav.readUInt32LE(40) !== wav.length - 44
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
  const runtime = runtimeInfo();
  const browser = await chromium.launch({
    channel: "msedge",
    args: ["--mute-audio"],
  });
  const results = {
    runtime,
    smoke: values.smoke,
    platform: os.type() + " " + os.release(),
    cpu: os.cpus()[0].model,
    memoryGiB: Math.round(os.totalmem() / 2 ** 30),
    edge: browser.version(),
    model: "Kokoro v1.0 INT8 af_heart CPU 4 threads",
    samples: values.smoke ? samples.slice(-1) : samples,
    runs: [],
  };
  let worker;
  console.log(backend, runtime.version, output);
  try {
    const page = await browser.newPage({ offline: true });
    await page.exposeFunction("synthesize", async (text) => {
      const start = performance.now();
      worker ??= startWorker();
      const wav = await worker.generate(text);
      return { ...wav, compute: Math.round(performance.now() - start) };
    });
    for (const sample of results.samples) {
      for (const mode of values.smoke ? ["split"] : ["whole", "split"]) {
        for (let i = 0; i < (values.smoke ? 1 : 4); i++) {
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
