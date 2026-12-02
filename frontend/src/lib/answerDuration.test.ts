import { describe, expect, it } from "vitest";
import { MAX_DURATION_MS, elapsedMs, formatDuration } from "./answerDuration";

describe("elapsedMs", () => {
  it("按毫秒返回两次取值之差", () => {
    expect(elapsedMs(1_000, 4_500)).toBe(3_500);
  });

  it("四舍五入到整毫秒", () => {
    expect(elapsedMs(0, 999.6)).toBe(1000);
  });

  it("超过十分钟按上限截断", () => {
    // 页面开着去接电话时，浏览器能算到几十分钟；截断而不是丢弃
    expect(elapsedMs(0, 45 * 60 * 1000)).toBe(MAX_DURATION_MS);
  });

  it("起点缺失返回 null 而不是 0", () => {
    // 0 在服务端会被当成「秒答」，凭空多一条异常
    expect(elapsedMs(null, 10_000)).toBeNull();
    expect(elapsedMs(undefined, 10_000)).toBeNull();
  });

  it("时钟回拨返回 null", () => {
    expect(elapsedMs(10_000, 5_000)).toBeNull();
  });

  it("非有限值不至于算出 NaN", () => {
    expect(elapsedMs(Number.NaN, 10)).toBeNull();
    expect(elapsedMs(0, Number.POSITIVE_INFINITY)).toBeNull();
  });

  it("刚好为零时返回 0（同一次事件循环内点击）", () => {
    expect(elapsedMs(5_000, 5_000)).toBe(0);
  });
});

describe("formatDuration", () => {
  it("分秒转换", () => {
    expect(formatDuration(12_300)).toBe("12 秒");
    expect(formatDuration(65_000)).toBe("1 分 05 秒");
    expect(formatDuration(60_000)).toBe("1 分");
    expect(formatDuration(400)).toBe("不到 1 秒");
  });

  it("没测到就说没记录", () => {
    expect(formatDuration(null)).toBe("未记录");
    expect(formatDuration(undefined)).toBe("未记录");
    expect(formatDuration(-1)).toBe("未记录");
  });
});
