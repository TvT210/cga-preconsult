import { describe, expect, it } from "vitest";
import { MAX_DURATION_MS, createTimer, elapsedMs, formatDuration } from "./answerDuration";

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

describe("createTimer（A-13 净停留）", () => {
  it("没有暂停时与墙钟一致", () => {
    const timer = createTimer(1_000);
    expect(timer.elapsed(6_000)).toBe(5_000);
  });

  it("朗读区间被扣掉", () => {
    // 题目出现 → 2 秒后开始朗读 → 念了 8 秒 → 又停留 3 秒才交卷
    const timer = createTimer(0);
    timer.pause("speaking", 2_000);
    timer.resume("speaking", 10_000);
    expect(timer.elapsed(13_000)).toBe(5_000);
  });

  it("页面切到后台期间不计时", () => {
    const timer = createTimer(0);
    timer.pause("hidden", 1_000);
    timer.resume("hidden", 60_000);
    expect(timer.elapsed(62_000)).toBe(3_000);
  });

  it("朗读中切到后台，先结束朗读仍保持暂停", () => {
    // 两个暂停源同时成立：只恢复一个不能继续计时，否则后台那段时间会被算进去
    const timer = createTimer(0);
    timer.pause("speaking", 1_000);
    timer.pause("hidden", 2_000);
    timer.resume("speaking", 5_000);
    expect(timer.pausedReasons()).toEqual(["hidden"]);
    expect(timer.elapsed(100_000)).toBe(1_000);
    timer.resume("hidden", 100_000);
    expect(timer.elapsed(101_000)).toBe(2_000);
  });

  it("同一原因重复暂停不重复计", () => {
    const timer = createTimer(0);
    timer.pause("speaking", 1_000);
    timer.pause("speaking", 3_000);
    timer.resume("speaking", 5_000);
    expect(timer.elapsed(5_000)).toBe(1_000);
  });

  it("未暂停的原因调 resume 不产生副作用", () => {
    const timer = createTimer(0);
    timer.resume("speaking", 2_000);
    expect(timer.elapsed(4_000)).toBe(4_000);
  });

  it("暂停中取时长按暂停起点结算", () => {
    // 暂停期间反复取（例如渲染时读一次）不能把暂停时间算进去
    const timer = createTimer(0);
    timer.pause("hidden", 2_000);
    expect(timer.elapsed(2_000)).toBe(2_000);
    expect(timer.elapsed(500_000)).toBe(2_000);
  });

  it("换题重置后清零，且暂停原因保留", () => {
    const timer = createTimer(0);
    timer.pause("hidden", 1_000);
    timer.reset(10_000);
    // 仍在后台：从重置时刻起继续暂停
    expect(timer.elapsed(50_000)).toBe(0);
    timer.resume("hidden", 50_000);
    expect(timer.elapsed(53_000)).toBe(3_000);
  });

  it("重置会丢掉上一题的累计暂停", () => {
    const timer = createTimer(0);
    timer.pause("speaking", 1_000);
    timer.resume("speaking", 4_000);
    timer.reset(4_000);
    expect(timer.elapsed(6_000)).toBe(2_000);
  });

  it("净时长同样截断到十分钟上限", () => {
    const tenMinutes = 10 * 60 * 1000;
    const timer = createTimer(0);
    timer.pause("hidden", 0);
    timer.resume("hidden", tenMinutes);
    // 后台十分钟被扣掉，净停留仍是 35 分钟，按上限截断
    expect(timer.elapsed(45 * 60 * 1000)).toBe(MAX_DURATION_MS);
  });

  it("时钟回拨返回 null 而不是负数", () => {
    const timer = createTimer(10_000);
    expect(timer.elapsed(5_000)).toBeNull();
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
