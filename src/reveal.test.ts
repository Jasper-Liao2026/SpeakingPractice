import { afterEach, expect, it, vi } from "vitest";
import { CharacterReveal } from "./reveal";

afterEach(() => {
  vi.useRealTimers();
});
it("首字符立即显示，单词内逐字符推进，分批补回后保留原文", () => {
  vi.useFakeTimers();
  const done = vi.fn();
  const reveal = new CharacterReveal(() => {}, done);
  reveal.update("I'm");
  expect(reveal.visible).toBe("I");
  vi.advanceTimersByTime(50);
  expect(reveal.visible).toBe("I'");
  vi.advanceTimersByTime(800);
  reveal.update("I'm home,\nare you?", true);
  expect(reveal.visible).toBe("I'm h");
  vi.advanceTimersByTime(200);
  expect(reveal.visible).toBe("I'm home,");
  vi.advanceTimersByTime(119);
  expect(reveal.visible).toBe("I'm home,");
  vi.advanceTimersByTime(1);
  expect(reveal.visible).toBe("I'm home,\na");
  vi.runAllTimers();
  expect(reveal.visible).toBe("I'm home,\nare you?");
  expect(done).toHaveBeenCalledOnce();
});
it("整段到达时组合字符一次出现，句末停顿且小数不延迟", () => {
  vi.useFakeTimers();
  const reveal = new CharacterReveal(
    () => {},
    () => {},
  );
  reveal.update("e\u0301. 👩‍💻 3.5", true);
  expect(reveal.visible).toBe("e\u0301");
  vi.advanceTimersByTime(249);
  expect(reveal.visible).toBe("e\u0301.");
  vi.advanceTimersByTime(1);
  expect(reveal.visible).toBe("e\u0301. 👩‍💻");
  vi.advanceTimersByTime(150);
  expect(reveal.visible).toBe("e\u0301. 👩‍💻 3.5");
});
it("小数点和后面的数字分批到达时不多等一次句末停顿", () => {
  vi.useFakeTimers();
  const reveal = new CharacterReveal(
    () => {},
    () => {},
  );
  reveal.update("3.");
  vi.advanceTimersByTime(75);
  expect(reveal.visible).toBe("3.");
  reveal.update("3.5", true);
  vi.advanceTimersByTime(25);
  expect(reveal.visible).toBe("3.5");
});
it("单字符立即完成，取消后旧进度不再更新", () => {
  vi.useFakeTimers();
  const done = vi.fn();
  const change = vi.fn();
  new CharacterReveal(change, done).update("I", true);
  expect(done).toHaveBeenCalledOnce();
  const reveal = new CharacterReveal(change, done);
  reveal.update("One more word.", true);
  reveal.cancel();
  vi.advanceTimersByTime(1000);
  expect(change).toHaveBeenCalledTimes(2);
  expect(done).toHaveBeenCalledOnce();
});
