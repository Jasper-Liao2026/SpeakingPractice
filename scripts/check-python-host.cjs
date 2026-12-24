// Windows 隔离入口端到端验证。只启动已构建的 python-sandbox 程序。
// 第二次启动必须复用原窗口。模拟后台丢失后，只有用户再次按 Enter 才能发送。
const fs = require("node:fs"),
  path = require("node:path"),
  os = require("node:os"),
  assert = require("node:assert/strict");
const { spawn, execFileSync } = require("node:child_process"),
  { chromium } = require("@playwright/test");
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const exe = path.resolve(
  __dirname,
  "../src-tauri/target/debug/speaking-practice.exe",
);
const binary = fs.readFileSync(exe);
assert(
  binary.includes(Buffer.from("sandbox-1")) &&
    !binary.includes(Buffer.from("chat.sqlite3")),
);
const root = fs.mkdtempSync(path.join(os.tmpdir(), "SP-T004-"));
const launch = () =>
  spawn(exe, [], {
    windowsHide: true,
    cwd: root,
    stdio: "ignore",
    env: {
      ...process.env,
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
        " AND Name='python.exe'\").ProcessId",
    ],
    { windowsHide: true, encoding: "utf8" },
  )
    .trim()
    .split(/\s+/)
    .filter(Boolean);
const first = launch();
let browser, second;
async function until(fn, ms = 15000) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    const value = await fn();
    if (value) return value;
    await wait(125);
  }
  throw Error("等待隔离程序超时 " + fn);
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
  page.setDefaultTimeout(8000);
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
  console.log("single instance", first.pid, python, second.exitCode);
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
  // 真实窗口使用本机人声检测。只传入隔离的全零样本，不申请麦克风或开启云服务。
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
  await configure("soe", "mock-new", "mockId");
  assert.equal((await snapshot()).settings.consent, null);
  await configure("clearSoe");
  assert.equal((await snapshot()).soe, false);
  console.log("local TTS and VAD, isolated SOE revoked", workers);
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
  assert.deepEqual(recovered.messages, data.messages);
  assert.equal(recovered.soe, false);
  assert.equal(recovered.settings.consent, null);
  assert.equal(recovered.settings.level, "C1");
  assert.deepEqual(children(Number(python[0])), []);
  console.log("recovered", after, await page.getByRole("alert").innerText());
  await page.getByLabel("关闭提示").click();
  await box.press("Enter");
  await until(async () => {
    const s = await snapshot();
    return s.messages[3]?.audio;
  });
  const restored = (await snapshot()).messages;
  assert.equal(restored.length, 4);
  assert.equal(restored[2].text, "retry exactly once");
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
    for (const proc of [first, second])
      if (proc && proc.exitCode === null) proc.kill();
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
