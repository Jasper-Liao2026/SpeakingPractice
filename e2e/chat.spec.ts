import { test, expect } from "@playwright/test";
import type { Message, Data } from "../src/session";

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    const data: Data = {
      messages: [],
      settings: { topic: 1, level: "B1", english: false, consent: null },
      deepseek: true,
      soe: false,
      pendingCleanup: false,
    };
    const saved = sessionStorage.getItem("saved");
    if (saved) Object.assign(data, JSON.parse(saved));
    let count = data.messages.length;
    let attempt = 0;
    const calls: string[] = [];
    const previews = new Map<string, { text: string; wav: number[] }>();
    const events = (name: string) =>
      new Promise<void>((resolve) =>
        window.addEventListener(name, () => resolve(), { once: true }),
      );
    const mock = {
      calls,
      data,
      previews,
      results: ["Pretty good!"] as (string | null)[],
      pause: false,
      failSave: false,
      pauseSave: false,
      holdSnapshot: false,
      flow: "",
      timing: {} as Record<string, number>,
      played: [] as number[],
      insert,
    };
    function insert(
      role: Message["role"],
      text: string,
      topic: number,
      voice = false,
    ) {
      const m: Message = {
        id: String(++count),
        role,
        text,
        topic,
        voice,
        audio: voice,
        errors: {},
        parent: null,
        detected: false,
        replied: false,
        consent: null,
        scores: null,
        translation: null,
        report: null,
        seconds: 1,
      };
      data.messages.push(m);
      return m;
    }
    const audio = new Map<string, ArrayBuffer>();
    const realAudio = window.Audio;
    window.Audio = class extends realAudio {
      constructor() {
        super();
        this.muted = true;
        this.addEventListener("playing", () => {
          mock.timing.playing ??= performance.now();
        });
        this.addEventListener("playing", () =>
          mock.played.push(this.playbackRate),
        );
      }
    };
    function sample() {
      const buffer = new ArrayBuffer(16044);
      const bytes = new Uint8Array(buffer);
      const view = new DataView(buffer);
      bytes.set(new TextEncoder().encode("RIFF"));
      bytes.set(new TextEncoder().encode("WAVEfmt "), 8);
      bytes.set(new TextEncoder().encode("data"), 36);
      for (const [offset, v] of [
        [4, 16036],
        [16, 16],
        [24, 16000],
        [28, 32000],
        [40, 16000],
      ])
        view.setUint32(offset, v, true);
      for (const [offset, v] of [
        [20, 1],
        [22, 1],
        [32, 2],
        [34, 16],
      ])
        view.setUint16(offset, v, true);
      return buffer;
    }
    async function invoke(
      command: string,
      {
        stage,
        index,
        failed,
        id,
        text,
        wav,
        action,
        progress,
        value,
        consent,
      }: Partial<{
        stage: string;
        index: number;
        failed: boolean;
        id: string;
        text: string;
        wav: number[];
        action: string;
        progress: { onmessage: (s: string) => void };
        value: string;
        consent: string | null;
      }> = {},
    ) {
      if (command === "stream_chat") stage = "chat";
      calls.push(stage ?? command);
      if (mock.flow === "disconnect-" + command) {
        mock.flow = "";
        previews.clear();
        throw "后端连接中断，请先核对历史记录。未自动重发请求。";
      }
      if (command === "sentence_audio") {
        mock.timing.synthesis ??= performance.now();
        if (mock.flow.startsWith("pace") && index === 0)
          await new Promise((r) => setTimeout(r, 700));
        if (!mock.flow || (mock.flow === "fail" && index === 1))
          throw "合成失败";
        return sample();
      }
      if (command === "finish_audio") {
        const reply = data.messages.find((m) => m.id === id)!;
        if (failed) {
          reply.errors.synthesize = "分句合成未完成，请重试合成。";
          throw reply.errors.synthesize;
        }
        reply.audio = true;
        audio.set(reply.id, sample());
        return;
      }
      if (command === "begin_preview") return String(++attempt);
      if (command === "discard_preview") return previews.delete(id!);
      if (command === "preview") {
        const result = mock.results.shift();
        if (mock.pause) {
          progress!.onmessage("Yesterday I go");
          await events("finish-" + id);
          progress!.onmessage("Yesterday I go shopping");
        }
        if (result === undefined) throw "本地识别失败";
        if (result) previews.set(id!, { text: result, wav: wav! });
        return result;
      }
      if (command === "confirm_preview") {
        if (mock.pauseSave) await events("finish-save");
        if (mock.failSave) throw "保存失败";
        const record = previews.get(id!)!;
        previews.delete(id!);
        const m = insert("user", record.text, data.settings.topic, true);
        audio.set(m.id, new Uint8Array(record.wav).buffer);
        m.detected = true;
        m.consent = consent ?? null;
        return structuredClone(m);
      }
      if (command === "configure" && action === "english") {
        data.settings.english = value === "true";
        return null;
      }
      if (command === "audio") return audio.get(id!);
      if (command === "snapshot") {
        if (mock.holdSnapshot) {
          await events("release-snapshot");
          throw "读取失败";
        }
        return structuredClone(data);
      }
      if (command === "configure" && action === "topic") {
        data.settings.topic++;
        return null;
      }
      if (command === "add") {
        if (text === "rejected") throw "保存失败";
        return structuredClone(insert("user", text!, data.settings.topic));
      }
      if (command === "remove") {
        data.messages = id ? data.messages.filter((m) => m.id !== id) : [];
        return;
      }
      const m = data.messages.find((m) => m.id === id);
      if (!m) throw "任务已取消";
      if (stage === "detect") m.detected = true;
      if (stage === "transcribe") {
        await new Promise((r) => setTimeout(r, 350));
        m.text = "Pretty good!";
      }
      if (stage === "analyze") {
        await new Promise<void>((resolve) =>
          window.addEventListener("release-score", () => resolve(), {
            once: true,
          }),
        );
        m.report = {
          grammar: { score: 98, reason: "自然" },
          structure: { score: 97, reason: "清楚" },
          issues: [],
          rewrite: m.text,
        };
      }
      if (stage === "chat") {
        if (m.text === "old") await new Promise((r) => setTimeout(r, 1100));
        if (!data.messages.includes(m)) throw "任务已取消";
        const sentences = mock.flow.startsWith("pace")
          ? ["I went there last summer.", "We had a really good time."]
          : mock.flow
            ? ["First sentence!", "And the rest"]
            : ["Reply " + m.text];
        if (mock.flow) {
          const replyId = "reply-" + m.id;
          const notify = progress as unknown as {
            onmessage: (event: {
              id: string;
              index?: number;
              delta?: string;
            }) => void;
          };
          mock.timing.arrival = performance.now();
          if (mock.flow === "pace-batch") {
            notify.onmessage({ id: replyId, delta: "I" });
            await new Promise((r) => setTimeout(r, 800));
            notify.onmessage({ id: replyId, delta: sentences[0].slice(1) });
          } else {
            notify.onmessage({
              id: replyId,
              delta:
                mock.flow === "pace-all" ? sentences.join(" ") : sentences[0],
            });
          }
          mock.timing.sentence = performance.now();
          notify.onmessage({ id: replyId, index: 0 });
          if (mock.flow === "hold" || mock.flow === "break")
            await events("rest");
          if (mock.flow === "break") {
            m.errors.chat = "Mia 的回复中断，内容未完成。请重试回复。";
            throw m.errors.chat;
          }
          if (!data.messages.includes(m)) throw "任务已取消";
          if (mock.flow !== "pace-all")
            notify.onmessage({ id: replyId, delta: " " + sentences[1] });
          notify.onmessage({ id: replyId, index: 1 });
        }
        m.replied = true;
        const answer = insert("assistant", sentences.join(" "), m.topic);
        if (mock.flow) answer.id = "reply-" + m.id;
        Object.assign(answer, { sentences });
        answer.parent = m.id;
        return structuredClone(answer);
      }
      if (stage === "synthesize") {
        if (!mock.flow) throw "本地合成失败";
        m.audio = true;
        delete m.errors.synthesize;
        audio.set(m.id, sample());
      }
      return structuredClone(m);
    }
    Object.assign(window, {
      mock,
      __TAURI_INTERNALS__: { invoke, transformCallback: () => 1 },
    });
  });
  await page.goto("/");
  await expect(page.getByText("今天想聊点什么？")).toBeVisible();
});
test("语言评分失败显示原因，确认后仅重试评分并保留原话", async ({ page }) => {
  await page.evaluate(() => {
    const m = window.mock.insert("user", "Pretty good!", 1, true);
    m.detected = true;
    m.replied = true;
    m.errors.analyze = "DeepSeek 未返回评分内容，请稍后重试语言评分。";
  });
  await page.getByText("重新开始话题").click();
  const summary = page.locator(".feedback summary");
  await expect(summary).toContainText("语言评分失败");
  await summary.click();
  await expect(page.locator(".feedback")).toContainText("未返回评分内容");
  const retry = page.getByRole("button", { name: "重试语言评分" });
  page.once("dialog", (dialog) => dialog.dismiss());
  await retry.click();
  expect(await page.evaluate(() => window.mock.calls)).not.toContain("analyze");
  page.once("dialog", (dialog) => dialog.accept());
  await retry.click();
  await expect(summary).toContainText("分析中");
  await page.evaluate(() => window.dispatchEvent(new Event("release-score")));
  await expect(summary).toContainText("语法 98");
  await expect(page.locator("article.user .bubble p")).toHaveText(
    "Pretty good!",
  );
  expect(
    await page.evaluate(() =>
      window.mock.calls.filter((s) => !["snapshot", "configure"].includes(s)),
    ),
  ).toEqual(["analyze"]);
});

test("顶栏收展侧栏保留草稿，打开设置仍能操作窗口", async ({ page }) => {
  const button = (name: string) =>
    page.getByRole("button", { name, exact: true });
  const box = page.locator("main textarea");
  for (const [width, height] of [
    [1180, 800],
    [580, 520],
  ]) {
    await page.setViewportSize({ width, height });
    await box.fill("My draft");
    await button("收起侧栏").click();
    await expect(page.locator("nav")).toBeHidden();
    await expect(box).toHaveValue("My draft");
    await expect(box).toBeInViewport();
    await button("展开侧栏").click();
    await expect(button("当前话题")).toHaveAttribute("aria-current", "true");
    await button("练习设置").click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await expect(page.getByRole("main")).toHaveJSProperty("inert", true);
    await box.evaluate((input) => input.focus());
    await expect(box).not.toBeFocused();
    for (const label of ["最小化", "最大化", "关闭窗口"]) {
      await button(label).click({ trial: true });
    }
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(box).toHaveValue("My draft");
  }
});
test("旧话题迟到时保留单个边界，失败的文字可继续编辑", async ({ page }) => {
  const box = page.getByRole("textbox");
  await box.fill("old");
  await box.press("Enter");
  await expect(page.getByText("回复中…")).toBeVisible();
  await page.getByText("重新开始话题").click();
  await expect(page.getByText("新话题", { exact: true })).toBeVisible();
  await box.fill("new");
  await box.press("Enter");
  await expect(page.locator("article.assistant p")).toHaveText([
    "Reply old",
    "Reply new",
  ]);
  await expect(page.locator("#topic2")).toHaveCount(1);
  await box.fill("rejected");
  await box.press("Enter");
  await expect(page.getByRole("alert")).toContainText("保存失败");
  await expect(box).toHaveValue("rejected");
});
test("长按松开等确认，后续对话按序回复，评分独立完成", async ({ page }) => {
  const box = page.getByRole("textbox");
  await box.press("Space");
  await expect(box).toHaveValue(" ");
  await page.locator("main").focus();
  await page.keyboard.down("Space");
  await expect(page.getByText(/录音中 1 秒/)).toBeVisible();
  await page.keyboard.up("Space");
  await expect(box).toHaveValue("Pretty good!");
  await expect(page.locator("article")).toHaveCount(0);
  await page.getByText("确认发送").click();
  await expect(box).toHaveValue(" ");
  await box.fill("next");
  await box.press("Enter");
  await expect(page.locator("article.assistant p")).toHaveText([
    "Reply Pretty good!",
    "Reply next",
  ]);
  await expect(page.locator("article.user")).toHaveCount(2);
  await expect(page.locator(".feedback summary")).toContainText("分析中");
  await page.evaluate(() => window.dispatchEvent(new Event("release-score")));
  await expect(page.locator(".feedback summary")).toContainText("语法 98");
  await page.locator(".feedback summary").click();
  await expect(page.getByText("依据转写 · Pretty good!")).toBeVisible();
  await page.locator("article.user").first().click({ button: "right" });
  await page.getByText("删除消息").click();
  await expect(page.locator(".feedback")).toHaveCount(0);
  await expect(page.locator("article.assistant")).toHaveCount(2);
  await page.getByRole("button", { name: "练习设置" }).click();
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByRole("button", { name: "清空聊天记录" }).click();
  await expect(page.locator("article")).toHaveCount(0);
});

declare global {
  interface Window {
    mock: {
      calls: string[];
      data: Data;
      results: (string | null)[];
      pause: boolean;
      failSave: boolean;
      holdSnapshot: boolean;
      pauseSave: boolean;
      flow: string;
      timing: Record<string, number>;
      played: number[];
      insert: (
        role: Message["role"],
        text: string,
        topic: number,
        voice?: boolean,
      ) => Message;
    };
  }
}
async function stopRecording(
  page: import("@playwright/test").Page,
  start = true,
) {
  if (start) await page.getByLabel("开始录音").click();
  await expect(page.getByText(/录音中 1 秒/)).toBeVisible();
  await page.getByText("停止", { exact: true }).click();
}

test("断线期间须等快照核对成功才可再次发送", async ({ page }) => {
  await page.evaluate(() => {
    window.mock.calls.length = 0;
    window.mock.holdSnapshot = true;
    window.mock.flow = "disconnect-add";
  });
  const box = page.getByRole("textbox");
  await box.fill("Same text");
  await box.press("Enter");
  await expect(page.getByRole("alert")).toContainText("先核对历史记录");
  const send = page.getByRole("button", { name: "发送", exact: true });
  await expect(send).toBeDisabled({ timeout: 1600 });
  await box.press("Enter");
  await expect(box).toHaveValue("Same text");
  expect(await page.evaluate(() => window.mock.calls)).toEqual([
    "add",
    "snapshot",
  ]);
  await page.evaluate(() => {
    window.mock.holdSnapshot = false;
    window.dispatchEvent(new Event("release-snapshot"));
  });
  const retry = page.getByRole("button", { name: /点击重新核对/ });
  await expect(retry).toBeVisible();
  await expect(send).toBeDisabled();
  await retry.click();
  await expect(send).toBeEnabled();
  await expect(page.getByRole("alert")).toContainText("先核对历史记录");
  expect(await page.evaluate(() => window.mock.calls)).toEqual([
    "add",
    "snapshot",
    "snapshot",
  ]);
});

test("断线后只刷新快照，保留文字和原音，失效的确认不能自动重发", async ({
  page,
}) => {
  await page.evaluate(() => {
    window.mock.calls.length = 0;
    window.mock.flow = "disconnect-add";
  });
  const box = page.getByRole("textbox");
  await box.fill("My draft");
  await box.press("Enter");
  await expect(box).toHaveValue("My draft");
  await expect(page.getByRole("alert")).toContainText("先核对历史记录");
  await expect
    .poll(() => page.evaluate(() => window.mock.calls))
    .toEqual(["add", "snapshot"]);
  await page.getByLabel("关闭提示").click();
  await stopRecording(page);
  const confirm = page.getByText("确认发送");
  await expect(confirm).toBeEnabled();
  await page.evaluate(() => {
    window.mock.calls.length = 0;
    window.mock.flow = "disconnect-confirm_preview";
    window.mock.results = ["Recovered"];
  });
  await confirm.click();
  await expect(confirm).toBeDisabled();
  await expect(box).toHaveValue(/预览已失效/);
  await expect
    .poll(() => page.evaluate(() => window.mock.calls))
    .toEqual(["confirm_preview", "snapshot"]);
  await page.getByRole("button", { name: "重试转写" }).click();
  await expect(box).toHaveValue("Recovered");
  await expect(confirm).toBeEnabled();
  await expect(page.locator("article")).toHaveCount(0);
});

test("多句逐段预览、只读、试听、保存失败重试和连点防重，窄窗常显全文", async ({
  page,
}) => {
  const full =
    "Yesterday I go shopping. I bought fifteen apples and took them home to share with my friends.";
  await page.setViewportSize({ width: 580, height: 520 });
  await page.evaluate((text) => {
    window.mock.pause = true;
    window.mock.results = [text];
    window.mock.data.settings.consent = "active";
  }, full);
  await page.getByText("重新开始话题").click();
  const box = page.locator("main textarea");
  await box.fill("unsubmitted");
  await stopRecording(page);
  const confirm = page.getByText("确认发送");
  await expect(box).toHaveValue("Yesterday I go");
  await expect(box).toHaveJSProperty("readOnly", true);
  await expect(confirm).toBeDisabled();
  await box.press("Enter");
  await page.evaluate(() => window.dispatchEvent(new Event("finish-1")));
  await expect(box).toHaveValue(full);
  await expect(confirm).toBeEnabled();
  await page.getByText(/试听/).click();
  await expect(page.locator(".composer").getByText(/暂停/)).toBeVisible();
  await expect(page.locator("article")).toHaveCount(0);
  expect(
    await page.evaluate(() =>
      window.mock.calls.filter((s) =>
        ["add", "confirm_preview", "chat", "analyze", "soe"].includes(s),
      ),
    ),
  ).toEqual([]);
  await page.evaluate(() => {
    window.mock.failSave = true;
  });
  await confirm.click();
  await expect(page.getByRole("alert")).toContainText("保存失败");
  await expect(box).toHaveValue(full);
  await page.evaluate(() => {
    window.mock.failSave = false;
  });
  await confirm.dblclick();
  await expect(box).toHaveValue("unsubmitted");
  await expect(page.locator("article.user")).toHaveCount(1);
  const bubble = page.locator("article.user .bubble");
  await expect(bubble.locator("p")).toHaveText(full);
  const listen = bubble.locator(".listen");
  await listen.click();
  await expect(listen).toHaveText("暂停");
  await expect(bubble.locator("p")).toHaveText(full);
  await listen.click();
  await expect(listen).toHaveText(/秒/);
  await expect(bubble.locator("p")).toHaveText(full);
  expect(
    await bubble.evaluate(
      (el) =>
        el.scrollWidth <= el.clientWidth &&
        el.querySelector("p")!.clientHeight > 30,
    ),
  ).toBe(true);
  await page.locator("summary").click();
  await expect(bubble.locator("p")).toHaveText(full);
  await page.locator("summary").click();
  expect(
    await page.evaluate(() =>
      window.mock.calls
        .filter((s) =>
          [
            "preview",
            "detect",
            "transcribe",
            "chat",
            "analyze",
            "soe",
          ].includes(s),
        )
        .sort(),
    ),
  ).toEqual(["analyze", "chat", "preview", "soe"]);
  await page.evaluate(() =>
    sessionStorage.setItem("saved", JSON.stringify(window.mock.data)),
  );
  await page.reload();
  await expect(bubble.locator("p")).toHaveText(full);
  await expect(listen).toBeVisible();
  expect(await page.evaluate(() => window.mock.calls)).toEqual(["snapshot"]);
});

test("A 迟到不能替换 B，丢弃和退出不发消息", async ({ page }) => {
  await page.evaluate(() => {
    window.mock.pause = true;
    window.mock.results = ["old", "new", "third"];
  });
  await stopRecording(page);
  await expect(page.getByRole("textbox")).toHaveValue("Yesterday I go");
  await page.getByRole("button", { name: "重录" }).click();
  await page.evaluate(() => {
    window.mock.pause = false;
  });
  await stopRecording(page, false);
  await expect(page.getByRole("textbox")).toHaveValue("new");
  await page.evaluate(() => window.dispatchEvent(new Event("finish-1")));
  await expect(page.getByRole("textbox")).toHaveValue("new");
  await page.getByText("丢弃").click();
  await expect(page.getByRole("textbox")).toHaveValue("");
  await stopRecording(page);
  await expect(page.getByRole("textbox")).toHaveValue("third");
  await page.evaluate(() => window.dispatchEvent(new Event("pagehide")));
  await expect(page.getByRole("textbox")).toHaveValue("");
  await expect(page.locator("article")).toHaveCount(0);
  expect(
    await page.evaluate(() =>
      window.mock.calls.filter((s) => s === "discard_preview"),
    ),
  ).toHaveLength(3);
});

test("静音只可重录，故障和空结果可用原音重试，恢复后等待确认", async ({
  page,
}) => {
  await page.evaluate(() => {
    window.mock.results = [null, "", "Retry worked."];
  });
  await stopRecording(page);
  const box = page.getByRole("textbox");
  await expect(box).toHaveValue(/人声/);
  await expect(page.getByText("确认发送")).toBeDisabled();
  await expect(page.getByText("重试转写")).toHaveCount(0);
  await page.getByRole("button", { name: "重录" }).click();
  await page.evaluate(() => {
    window.mock.results = [];
  });
  await stopRecording(page, false);
  await expect(box).toHaveValue("本地识别失败");
  await page.evaluate(() => {
    window.mock.results = ["", "Retry worked."];
  });
  await page.getByText("重试转写").click();
  await expect(box).toHaveValue(/未识别/);
  await expect(page.getByText("确认发送")).toBeDisabled();
  await page.getByText("重试转写").click();
  await expect(box).toHaveValue("Retry worked.");
  await expect(page.locator("article")).toHaveCount(0);
  await page.getByText("确认发送").click();
  await expect(page.locator("article.user .bubble p")).toHaveText(
    "Retry worked.",
  );
  expect(await page.evaluate(() => window.mock.calls)).not.toContain("soe");
});

test("长按到时自动预览，松键不发", async ({ page }) => {
  await page.clock.install();
  await page.locator("main").focus();
  await page.keyboard.down("Space");
  await expect(page.getByText(/录音中 1 秒/)).toBeVisible();
  await page.clock.fastForward(54000);
  await expect(page.getByText(/60 秒自动停止/)).toBeVisible();
  await page.clock.fastForward(6000);
  await page.keyboard.up("Space");
  await expect(page.getByRole("textbox")).toHaveValue("Pretty good!");
  await expect(page.locator("article")).toHaveCount(0);
  await page.getByText("确认发送").click();
  await expect(page.locator("article.user")).toHaveCount(1);
});

test("历史原文、缺失转写手动重试和 Mia 原文开关互不影响", async ({ page }) => {
  await page.evaluate(() => {
    const { insert } = window.mock;
    Object.assign(insert("user", "Old transcript.", 1, true), {
      detected: true,
      replied: true,
    });
    Object.assign(insert("assistant", "Hello Mia.", 1), { audio: true });
    insert("user", "", 1, true).detected = true;
  });
  await page.getByText("重新开始话题").click();
  const old = page.locator("article.user .bubble p").first();
  await expect(old).toHaveText("Old transcript.");
  await expect(page.locator("article.assistant p")).toHaveCount(0);
  expect(await page.evaluate(() => window.mock.calls)).not.toContain(
    "transcribe",
  );
  await page.getByText("练习设置").click();
  await page.getByLabel(/始终显示/).check();
  await page.keyboard.press("Escape");
  await expect(page.locator("article.assistant p")).toHaveText("Hello Mia.");
  await expect(old).toHaveText("Old transcript.");
  await page.getByText("重试转写").click();
  await expect(page.locator("article.user .bubble p")).toHaveText([
    "Old transcript.",
    "Pretty good!",
  ]);
});

test("确认保存尚未返回时清空，不启动旧语音的对话或评测", async ({ page }) => {
  await page.evaluate(() => {
    window.mock.pauseSave = true;
    window.mock.data.settings.consent = "enabled";
    window.mock.insert("user", "existing", 1);
  });
  await page.getByText("重新开始话题").click();
  await stopRecording(page);
  await page.getByText("确认发送").click();
  await expect(page.getByText("保存中…")).toBeVisible();
  await page.getByText("练习设置").click();
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByRole("button", { name: "清空聊天记录" }).click();
  await page.evaluate(() => window.dispatchEvent(new Event("finish-save")));
  await expect(page.locator("article")).toHaveCount(0);
  const calls = await page.evaluate(() => window.mock.calls);
  expect(calls).toContain("remove");
  expect(calls.filter((s) => ["chat", "analyze", "soe"].includes(s))).toEqual(
    [],
  );
});

for (const voice of [false, true])
  test(
    "后文等待首句播放，单气泡回听慢放 " + (voice ? "语音" : "文字"),
    async ({ page }) => {
      await page.evaluate(() => {
        window.mock.flow = "hold";
      });
      if (voice) {
        await stopRecording(page);
        await page.getByText("确认发送").click();
      } else {
        await page.getByRole("textbox").fill("hello");
        await page.getByRole("textbox").press("Enter");
      }
      await expect
        .poll(() => page.evaluate(() => window.mock.played.length))
        .toBe(1);
      await expect(page.locator("article.assistant")).toHaveCount(1);
      expect(await page.evaluate(() => window.mock.data.messages.length)).toBe(
        1,
      );
      await page.evaluate(() => window.dispatchEvent(new Event("rest")));
      await expect
        .poll(() => page.evaluate(() => window.mock.played.length))
        .toBe(2);
      await expect(page.locator("article.assistant")).toHaveCount(1);
      await page.getByText("播放语音", { exact: true }).waitFor();
      await page.getByText("0.75×").click();
      await expect
        .poll(() => page.evaluate(() => window.mock.played))
        .toEqual([1, 1, 0.75]);
      await page.getByText("查看全文", { exact: true }).click();
      await expect(page.locator("article.assistant p")).toHaveText(
        "First sentence! And the rest",
      );
    },
  );

test("断流不留下残句，后续消息继续，第二句失败只修复本地音频", async ({
  page,
}) => {
  await page.evaluate(() => {
    window.mock.flow = "break";
  });
  const box = page.getByRole("textbox");
  await box.fill("one");
  await box.press("Enter");
  await expect
    .poll(() => page.evaluate(() => window.mock.played.length))
    .toBe(1);
  await page.evaluate(() => window.dispatchEvent(new Event("rest")));
  await expect(page.getByRole("button", { name: "重试回复" })).toBeVisible();
  await expect(page.locator("article.assistant")).toHaveCount(0);
  await page.evaluate(() => {
    window.mock.flow = "fail";
  });
  await box.fill("two");
  await box.press("Enter");
  await expect(page.locator("article.assistant p")).toHaveText(
    "First sentence! And the rest",
  );
  await expect
    .poll(() => page.evaluate(() => window.mock.played.length))
    .toBe(2);
  await page.getByRole("button", { name: "重试合成" }).click();
  await expect(page.getByText("0.75×")).toBeVisible();
  await page.getByText("播放语音", { exact: true }).waitFor();
  expect(
    await page.evaluate(() => window.mock.calls.filter((c) => c === "chat")),
  ).toHaveLength(2);
  expect(await page.evaluate(() => window.mock.played)).toHaveLength(2);
});

for (const mode of ["pace-all", "pace-batch"])
  test("英文逐字符显示独立于语音 " + mode, async ({ page }) => {
    await page.evaluate((mode) => {
      const { mock } = window;
      mock.flow = mode;
      mock.data.settings.english = true;
      const timing = mock.timing;
      new MutationObserver(() => {
        const text = document.querySelector("article.assistant p")?.textContent;
        if (!text) return;
        if (
          [
            "I",
            "I w",
            "I we",
            "I wen",
            "I went",
            "I went there last summer. We had a really good time.",
          ].includes(text)
        )
          timing[text] ??= performance.now();
      }).observe(document.body, {
        subtree: true,
        childList: true,
        characterData: true,
      });
    }, mode);
    await page.getByText("重新开始话题").click();
    const box = page.getByRole("textbox");
    await box.fill("Travel");
    await box.press("Enter");
    const english = page.locator("article.assistant p");
    await expect(english).toBeVisible();
    const bubble = page.locator("article.assistant");
    await bubble.getByRole("button", { name: "暂停" }).click();
    const paused = await english.innerText();
    await expect(english).not.toHaveText(paused);
    await bubble.getByText("0.75×").click();
    await expect(english).toHaveText(
      "I went there last summer. We had a really good time.",
    );
    const timing = await page.evaluate(() => window.mock.timing);
    console.log(
      mode,
      Object.fromEntries(
        Object.entries(timing).map(([k, v]) => [
          k,
          Math.round(v - timing.arrival),
        ]),
      ),
    );
    expect(timing.I - timing.arrival).toBeLessThan(280);
    expect(timing.synthesis - timing.sentence).toBeLessThan(250);
    expect(timing.playing).toBeLessThan(
      timing["I went there last summer. We had a really good time."],
    );
    for (const [before, after] of [
      ["I w", "I we"],
      ["I we", "I wen"],
      ["I wen", "I went"],
    ]) {
      expect(timing[after] - timing[before]).toBeGreaterThan(20);
    }
  });

test("隐藏时手动查看本条，后文自动补齐", async ({ page }) => {
  await page.evaluate(() => {
    window.mock.flow = "hold";
  });
  const box = page.getByRole("textbox");
  await box.fill("One");
  await box.press("Enter");
  const bubble = page.locator("article.assistant").first();
  await expect(bubble.getByText("查看全文")).toBeVisible();
  await expect(bubble.locator("p")).toHaveCount(0);
  await bubble.getByText("查看全文").click();
  await expect(bubble.locator("p")).toHaveText("First sentence!");
  await page.evaluate(() => window.dispatchEvent(new Event("rest")));
  await expect(bubble.locator("p")).toHaveText("First sentence! And the rest");
  await page.evaluate(() => {
    window.mock.flow = "next";
  });
  await box.fill("Two");
  await box.press("Enter");
  await expect(page.locator("article.assistant")).toHaveCount(2);
  await expect(page.locator("article.assistant p")).toHaveCount(1);
});
