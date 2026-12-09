import { describe, expect, it } from "vitest";

import type { AssessmentQuality } from "./types";
import {
  flagTone,
  formatSeconds,
  qualityCardTone,
  qualityMetricsLine,
  qualityTone,
  shouldShowQuality,
} from "./qualityView";

function quality(patch: Partial<AssessmentQuality> = {}): AssessmentQuality {
  return {
    level: "attention",
    level_label: "建议留意",
    summary: "有 1 处建议留意。",
    flags: [
      {
        code: "straight_lining",
        severity: "medium",
        title: "连续几题选了同一个答案",
        detail: "有连续 6 题都选了「否」。",
        advice: "如果有题是随手点的，可以说一声。",
      },
    ],
    metrics: {
      total: 10,
      answered: 10,
      skipped: 0,
      unanswered: 0,
      proxy_answered: 0,
      proxy_ratio: 0,
      average_seconds: 18.5,
      span_seconds: 185,
      fast_items: 0,
      longest_run: 6,
      longest_run_label: "否",
      average_source: "duration",
      measured_items: 10,
      excluded_gaps: 0,
      pending: 0,
    },
    ...patch,
  };
}

describe("质量等级到配色", () => {
  it("suspect 用 alert，attention 用 notice", () => {
    expect(qualityTone("suspect")).toBe("alert");
    expect(qualityTone("attention")).toBe("notice");
  });

  it("ok 与未知值都按正常处理", () => {
    expect(qualityTone("ok")).toBe("ok");
    expect(qualityTone(undefined)).toBe("ok");
    expect(qualityTone("")).toBe("ok");
  });

  it("卡片外框跟着等级走", () => {
    expect(qualityCardTone("suspect")).toContain("amber-400");
    expect(qualityCardTone("ok")).toContain("slate");
  });
});

describe("要不要显示质量卡片", () => {
  it("没有数据不显示", () => {
    expect(shouldShowQuality(null)).toBe(false);
    expect(shouldShowQuality(undefined)).toBe(false);
  });

  it("无提示不显示：结果页不该多出一张空卡片", () => {
    expect(shouldShowQuality(quality({ level: "ok", flags: [] }))).toBe(false);
  });

  it("有提示且等级非 ok 才显示", () => {
    expect(shouldShowQuality(quality())).toBe(true);
    expect(shouldShowQuality(quality({ level: "suspect" }))).toBe(true);
  });

  it("等级写 ok 但带了提示时仍不显示（以等级为准）", () => {
    expect(shouldShowQuality(quality({ level: "ok" }))).toBe(false);
  });
});

describe("提示配色", () => {
  it("最高档用琥珀色而不是红色", () => {
    const cls = flagTone("high");
    expect(cls).toContain("amber-400");
    expect(cls).not.toContain("red");
  });

  it("low 用中性灰：代答不是错误", () => {
    expect(flagTone("low")).toContain("slate");
    expect(flagTone(undefined)).toContain("slate");
  });
});

describe("秒数说人话", () => {
  it("一秒以内不说 0 秒", () => {
    expect(formatSeconds(0.4)).toBe("不到 1 秒");
    expect(formatSeconds(0)).toBe("不到 1 秒");
  });

  it("整数秒不带小数", () => {
    expect(formatSeconds(20)).toBe("20 秒");
    expect(formatSeconds(3.4)).toBe("3 秒");
  });

  it("超过一分钟换算成分", () => {
    expect(formatSeconds(65)).toBe("1 分 5 秒");
    expect(formatSeconds(120)).toBe("2 分");
  });

  it("缺失值给破折号，不显示 NaN", () => {
    expect(formatSeconds(null)).toBe("—");
    expect(formatSeconds(undefined)).toBe("—");
    expect(formatSeconds(Number.NaN)).toBe("—");
  });
});

describe("指标行", () => {
  it("答过题时给出题数、平均耗时、最长连选", () => {
    const line = qualityMetricsLine(quality());
    expect(line).toContain("已答 10/10 题");
    expect(line).toContain("平均每题 19 秒");
    expect(line).toContain("连续同选项最多 6 题");
  });

  it("一题没答时不显示平均耗时", () => {
    const empty = quality({
      metrics: {
        ...quality().metrics,
        answered: 0,
        average_seconds: null,
        longest_run: 0,
      },
    });
    expect(qualityMetricsLine(empty)).toBe("");
  });

  it("没有连选时不提这一段", () => {
    const flat = quality({ metrics: { ...quality().metrics, longest_run: 1 } });
    expect(qualityMetricsLine(flat)).not.toContain("连续同选项");
  });
});
