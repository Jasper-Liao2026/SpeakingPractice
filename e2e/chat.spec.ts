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
    let count = 0;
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
    async function invoke(
      command: string,
      { stage, id, text, wav, action }: Record<string, string> = {},
    ) {
      if (command === "snapshot") return structuredClone(data);
      if (command === "configure" && action === "topic") {
        data.settings.topic++;
        return null;
      }
      if (command === "add") {
        if (text === "rejected") throw "保存失败";
        return structuredClone(
          insert("user", text, data.settings.topic, !!wav),
        );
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
        m.replied = true;
        const answer = insert("assistant", "Reply " + m.text, m.topic);
        answer.parent = m.id;
        return structuredClone(answer);
      }
      if (stage === "synthesize") throw "本地合成失败";
      return structuredClone(m);
    }
    Object.assign(window, { __TAURI_INTERNALS__: { invoke } });
  });
  await page.goto("/");
  await expect(page.getByText("今天想聊点什么？")).toBeVisible();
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
test("长按松开只发一次，语音转写慢仍按序回复，评分独立完成", async ({
  page,
}) => {
  const box = page.getByRole("textbox");
  await box.press("Space");
  await expect(box).toHaveValue(" ");
  await page.locator("main").focus();
  await page.keyboard.down("Space");
  await expect(page.getByText(/录音中 1 秒/)).toBeVisible();
  await page.keyboard.up("Space");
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
