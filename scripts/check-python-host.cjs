// 默认验证源码隔离窗口。--candidate <宿主 exe 绝对路径> 仅以隔离参数启动候选程序。
// 第二次启动必须复用原窗口。模拟后台丢失后，只有用户再次按 Enter 才能发送。
const fs = require("node:fs"),
  path = require("node:path"),
  os = require("node:os"),
  assert = require("node:assert/strict");
const { spawn, execFileSync } = require("node:child_process"),
  { chromium } = require("@playwright/test");
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const args = process.argv.slice(2);
const candidate = args.length > 0;
if (candidate) {
  assert(
    args.length === 2 &&
      args[0] === "--candidate" &&
      path.isAbsolute(args[1]) &&
      path.extname(args[1]).toLowerCase() === ".exe",
    "用法：node scripts/check-python-host.cjs [--candidate <宿主 exe 绝对路径>]",
  );
}
const exe = candidate
  ? args[1]
  : path.resolve(__dirname, "../src-tauri/target/debug/speaking-practice.exe");
const binary = fs.readFileSync(exe);
const packaged = binary.includes("candidate-test-1");
if (candidate) {
  assert(packaged && binary.includes("--isolated-test"), "缺少候选隔离入口");
  const backend = path.join(path.dirname(exe), "backend");
  assert(fs.statSync(path.join(backend, "sp-backend.exe")).isFile());
  assert(fs.statSync(path.join(backend, "speech")).isDirectory());
} else {
  assert(
    !packaged &&
      binary.includes("sandbox-1") &&
      !binary.includes("chat.sqlite3"),
    "请先构建 python-sandbox 隔离窗口",
  );
}
const processName = candidate ? "sp-backend.exe" : "python.exe";
const root = fs.mkdtempSync(path.join(os.tmpdir(), "SP-T004-"));
// Windows 环境键忽略大小写，移除原有 Path，确保没有开发工具回退路径。
const env = candidate
  ? Object.fromEntries(
      Object.entries(process.env).filter(
        ([name]) => !/^(path$|python|_?pyi_|webview2_)/i.test(name),
      ),
    )
  : { ...process.env };
if (candidate) env.PATH = path.join(process.env.SystemRoot, "System32");
const launch = () =>
  spawn(exe, candidate ? ["--isolated-test"] : [], {
    windowsHide: true,
    cwd: root,
    stdio: "ignore",
    env: {
      ...env,
      WEBVIEW2_USER_DATA_FOLDER: root,
      WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS:
        "--remote-debugging-port=0 --mute-audio",
    },
  });
const children = (id) =>
  execFileSync(
    "powershell.exe",
    [
      "-NoProfile",
      "-Command",
      '(Get-CimInstance Win32_Process -Filter "ParentProcessId=' +
        id +
        ` AND Name='${processName}'").ProcessId`,
    ],
    { windowsHide: true, encoding: "utf8" },
  )
    .trim()
    .split(/\s+/)
    .filter(Boolean);
const first = launch();
let browser, second;
async function until(fn, ms = candidate ? 30000 : 15000) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    const value = await fn();
    if (value) return value;
    await wait(125);
  }
  throw Error("等待隔离程序超时 " + fn);
}

// 在 WebView2 内复用上一条本地回复，音频不经过调试端口或实体设备。
async function voiceRound(sourceId) {
  const api = window.__TAURI_INTERNALS__;
  const invoke = (op, args) => api.invoke(op, args);
  const check = (ok, message) => {
    if (!ok) throw Error(message);
  };
  // 与 compare_speech.py 一样，每三个 24 kHz 样点取两个。两段中间留静音，
  // 十秒输入超过管道的单块上限，同时覆盖累计转写和多块原音回读。
  const source = await invoke("audio", { id: sourceId });
  const pcm = new Int16Array(source, 44);
  const wav = new Uint8Array(44 + 10 * 32000);
  wav.set(new Uint8Array(source, 0, 44));
  const header = new DataView(wav.buffer);
  header.setUint32(4, wav.length - 8, true);
  header.setUint32(24, 16000, true);
  header.setUint32(28, 32000, true);
  header.setUint32(40, wav.length - 44, true);
  const samples = new Int16Array(wav.buffer, 44);
  for (let start of [8000, 88000]) {
    for (let i = 0; i + 2 < pcm.length; i += 3) {
      samples[start++] = pcm[i];
      samples[start++] = pcm[i + 1];
    }
  }

  // Channel 的结束帧可能先于最后一个事件到达，命令结果也可能先于回调。
  async function stream(op, args, onMessage) {
    const frames = new Map();
    const done = Promise.withResolvers();
    let end, timer, protocolError;
    let next = 0;
    const channel = api.transformCallback((frame) => {
      if (
        !Number.isSafeInteger(frame.index) ||
        frame.index < 0 ||
        frames.has(frame.index) ||
        (end !== undefined && ("end" in frame || frame.index >= end)) ||
        ("end" in frame && [...frames.keys()].some((i) => i >= frame.index))
      ) {
        protocolError = Error(op + " 进度帧重复或越界");
        done.resolve();
        return;
      }
      if ("end" in frame) end = frame.index;
      else {
        frames.set(frame.index, frame.message);
        while (frames.has(next)) {
          onMessage?.(frames.get(next));
          next++;
        }
      }
      if (next === end) done.resolve();
    });
    try {
      const value = await invoke(op, {
        ...args,
        progress: "__CHANNEL__:" + channel,
      });
      timer = setTimeout(
        () => done.reject(Error(op + " 进度通道未结束")),
        5000,
      );
      await done.promise;
      if (protocolError) throw protocolError;
      return {
        value,
        events: Array.from({ length: end }, (_, i) => frames.get(i)),
      };
    } finally {
      clearTimeout(timer);
      api.unregisterCallback(channel);
    }
  }

  const before = await invoke("snapshot");
  const id = await invoke("begin_preview");
  const preview = await stream("preview", { id, wav: Array.from(wav) });
  check(
    preview.value &&
      preview.events.length === 1 &&
      preview.value.startsWith(preview.events[0] + " "),
    "累计转写与终值不符",
  );
  const pending = await invoke("snapshot");
  check(JSON.stringify(pending) === JSON.stringify(before), "预览改变了历史");
  const confirm = () =>
    invoke("confirm_preview", { id, consent: before.settings.consent });
  const attempts = await Promise.allSettled([confirm(), confirm()]);
  const voice = attempts.find((a) => a.status === "fulfilled")?.value;
  check(
    voice?.text === preview.value &&
      voice.consent === before.settings.consent &&
      attempts.some((a) => a.reason === "任务已取消"),
    "重复确认必须只保存一次",
  );

  let part;
  const [chat, report, soe] = await Promise.all([
    stream("stream_chat", { id: voice.id }, (event) => {
      if (event.index === 0) part = invoke("sentence_audio", event);
    }),
    invoke("process", { id: voice.id, stage: "analyze" }),
    invoke("process", { id: voice.id, stage: "soe" }),
  ]);
  const reply = chat.value;
  check(
    reply.parent === voice.id &&
      reply.text === "Pretty good!" &&
      chat.events.length === 3 &&
      chat.events.every((e) => e.id === reply.id) &&
      chat.events[0].delta === "Pretty " &&
      chat.events[1].delta === "good!" &&
      chat.events[2].index === 0,
    "流式事件顺序或归属异常",
  );
  check(
    report.report.grammar.score === 0 &&
      report.report.partial &&
      soe.scores.accuracy === 0,
    "并发评分未保留零分",
  );
  const sentence = new Uint8Array(await part);
  check(sentence.length > 4844, "分句未返回本机合成音频");
  await invoke("finish_audio", { id: reply.id, failed: false });
  const translated = await invoke("process", {
    id: reply.id,
    stage: "translate",
  });
  check(translated.translation === "很好！", "按需翻译失败");

  async function replay() {
    for (const [key, expected] of [
      [voice.id, wav],
      [reply.id, sentence],
    ]) {
      const actual = new Uint8Array(await invoke("audio", { id: key }));
      check(
        actual.length === expected.length &&
          actual.every((v, i) => v === expected[i]),
        "原音或整条回复回读不一致",
      );
    }
  }
  await replay();
  return { replay, sizes: [wav.length, sentence.length] };
}

(async () => {
  const file = await until(() => {
    if (first.exitCode !== null) throw Error("请先关闭其他隔离窗口");
    return fs
      .readdirSync(root, { recursive: true })
      .find((s) => s.endsWith("DevToolsActivePort"));
  });
  const port = Number(
    fs.readFileSync(path.join(root, file), "utf8").split("\n")[0],
  );
  browser = await chromium.connectOverCDP("http://127.0.0.1:" + port);
  const page = await until(() =>
    browser
      .contexts()[0]
      ?.pages()
      .find((p) => p.url().includes("tauri.localhost")),
  );
  page.setDefaultTimeout(candidate ? 30000 : 8000);
  await page.getByText("今天想聊点什么？").waitFor();
  const python = await until(() => {
    const list = children(first.pid);
    return list.length === 1 && list;
  });
  assert.equal(python.length, 1);
  second = launch();
  await until(() => second.exitCode !== null);
  assert.equal(second.exitCode, 0);
  assert.deepEqual(children(first.pid), python);
  console.log(
    "single instance",
    first.pid,
    processName,
    python,
    second.exitCode,
  );
  const box = page.getByRole("textbox");
  await box.fill("Hello, test!");
  await box.press("Enter");
  await page.locator("article.assistant .listen").waitFor();
  const snapshot = () =>
    page.evaluate(() => window.__TAURI_INTERNALS__.invoke("snapshot"));
  const data = await until(async () => {
    const s = await snapshot();
    return s.messages[1]?.audio && s;
  });
  assert.equal(data.messages[1].text, "Pretty good!");
  const audio = await page.evaluate(async (id) => {
    const wav = await window.__TAURI_INTERNALS__.invoke("audio", { id });
    const view = new DataView(wav);
    return {
      bytes: wav.byteLength,
      rate: view.getUint32(24, true),
      size: view.getUint32(40, true),
      signature: String.fromCharCode(...new Uint8Array(wav, 0, 4)),
    };
  }, data.messages[1].id);
  assert.equal(audio.signature, "RIFF");
  assert.equal(audio.rate, 24000);
  assert.ok(audio.bytes > 4844);
  assert.equal(audio.size, audio.bytes - 44);
  console.log("WebView2", data.messages.length, data.messages[1].text, audio);
  // 先用全零样本走人声检测，不申请麦克风。隔离窗口只使用内存云服务替身。
  const silent = fs.readFileSync(
    path.resolve(__dirname, "../specs/002-python-backend/baseline/16000.wav"),
  );
  silent.fill(0, 44);
  const detected = await page.evaluate(async (wav) => {
    const api = window.__TAURI_INTERNALS__;
    const id = await api.invoke("begin_preview");
    const channel = api.transformCallback(() => {});
    try {
      return await api.invoke("preview", {
        id,
        wav,
        progress: "__CHANNEL__:" + channel,
      });
    } finally {
      api.unregisterCallback(channel);
    }
  }, Array.from(silent));
  assert.equal(detected, null);
  assert.deepEqual((await snapshot()).messages, data.messages);
  const workers = children(Number(python[0]));
  assert.equal(workers.length, 2);
  const configure = (action, value = "", secretId = "") =>
    page.evaluate(
      (args) => window.__TAURI_INTERNALS__.invoke("configure", args),
      { action, value, secretId },
    );
  await configure("level", "C1");
  await configure("enable");
  assert.ok((await snapshot()).settings.consent);
  const round = await page.evaluateHandle(voiceRound, data.messages[1].id);
  const saved = await snapshot();
  assert.equal(saved.messages.length, 4);
  const [, , voice, reply] = saved.messages;
  assert.equal(voice.seconds, 10);
  assert.equal(voice.report.grammar.score, 0);
  assert.equal(voice.scores.accuracy, 0);
  assert.equal(reply.parent, voice.id);
  assert.equal(reply.translation, "很好！");
  assert.ok(voice.replied && voice.audio && reply.audio);
  assert.deepEqual(children(Number(python[0])).sort(), workers.sort());
  console.log(
    "voice, concurrent chat + scores, translation, WAV",
    await round.evaluate((r) => r.sizes),
  );
  await configure("soe", "mock-new", "mockId");
  assert.equal((await snapshot()).settings.consent, null);
  await configure("clearSoe");
  assert.equal((await snapshot()).soe, false);
  console.log("local TTS and ASR with VAD, isolated SOE revoked", workers);
  assert.deepEqual(children(first.pid), python);
  process.kill(Number(python[0]));
  await wait(350);
  await box.fill("retry exactly once");
  await box.press("Enter");
  await page.getByRole("alert").waitFor();
  await until(async () => (await box.inputValue()) === "retry exactly once");
  const after = await until(() => {
    const list = children(first.pid);
    return list.length === 1 && list[0] !== python[0] && list;
  });
  const recovered = await snapshot();
  assert.deepEqual(recovered.messages, saved.messages);
  assert.equal(recovered.soe, false);
  assert.equal(recovered.settings.consent, null);
  assert.equal(recovered.settings.level, "C1");
  assert.deepEqual(children(Number(python[0])), []);
  await round.evaluate((r) => r.replay());
  await round.dispose();
  assert.deepEqual(children(Number(after[0])), []);
  console.log("recovered", after, await page.getByRole("alert").innerText());
  await page.getByLabel("关闭提示").click();
  await box.press("Enter");
  await until(async () => {
    const s = await snapshot();
    return s.messages[5]?.audio;
  });
  const restored = (await snapshot()).messages;
  assert.equal(restored.length, 6);
  assert.deepEqual(restored.slice(0, 4), saved.messages);
  assert.equal(restored[4].text, "retry exactly once");
  console.log("resend by user only");
  await page
    .getByRole("button", { name: "关闭窗口" })
    .click()
    .catch(() => {});
  await until(() => first.exitCode !== null);
  assert.equal(first.exitCode, 0);
  assert.deepEqual(children(first.pid), []);
  console.log("exit", first.exitCode, "no remaining child");
})()
  .catch((e) => {
    console.error(e);
    process.exitCode = 1;
  })
  .finally(async () => {
    await browser?.close().catch(() => {});
    for (const proc of [first, second]) {
      if (proc && proc.exitCode === null && proc.signalCode === null) {
        proc.kill();
        await until(() => proc.exitCode !== null || proc.signalCode !== null);
      }
    }
    // 只清理本次 mkdtemp 创建的 WebView2 测试目录。
    if (
      path.dirname(root) === path.resolve(os.tmpdir()) &&
      path.basename(root).startsWith("SP-T004-")
    ) {
      fs.rmSync(root, {
        recursive: true,
        force: true,
        maxRetries: 10,
        retryDelay: 250,
      });
    }
  });
