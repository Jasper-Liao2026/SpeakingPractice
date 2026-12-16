// 按可见字符切分，组合重音和表情符号共用一个显示位置。
const segmenter = new Intl.Segmenter("en", { granularity: "grapheme" });

export class CharacterReveal {
  private count = 0;
  private text = "";
  private ends: number[] = [];
  private lastAt = 0;
  private timer?: ReturnType<typeof setTimeout>;
  private complete = false;

  constructor(
    private change: () => void,
    private done: () => void,
  ) {}

  get visible() {
    return this.text.slice(0, this.ends[this.count - 1] ?? 0);
  }

  update(text: string, complete = false) {
    this.text = text.trim();
    this.complete = complete;
    this.ends = Array.from(
      segmenter.segment(this.text),
      ({ index, segment }) => index + segment.length,
    );
    this.advance();
  }

  // 等后一个字符到达再判断停顿，以免把分批返回的小数点当成句末。
  private interval() {
    if (!this.count) return 0;
    const end = this.ends[this.count - 1];
    if (!/\s/u.test(this.text[end])) return 50;
    const last = this.text[end - 1];
    if (/[.!?。！？]/u.test(last)) return 200;
    if (/[,;:，；：]/u.test(last)) return 120;
    return 50;
  }

  private advance = (): void => {
    if (this.timer !== undefined) return;
    if (this.count < this.ends.length) {
      const delay = this.lastAt + this.interval() - performance.now();
      if (delay > 0) {
        this.timer = setTimeout(() => {
          this.timer = undefined;
          this.advance();
        }, Math.ceil(delay));
        return;
      }
      // 空白与下一个字符一起显示，避免词间出现额外空拍。
      do {
        this.count++;
      } while (
        this.count < this.ends.length &&
        /\s/u.test(this.text[this.ends[this.count - 1] - 1])
      );
      this.lastAt = performance.now();
      this.change();
      if (this.count < this.ends.length) return this.advance();
    }
    if (this.complete && this.count >= this.ends.length) this.done();
  };

  cancel() {
    clearTimeout(this.timer);
    this.timer = undefined;
  }
}
