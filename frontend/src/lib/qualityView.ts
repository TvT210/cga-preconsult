/**
 * 采集质量提示的展示逻辑（纯函数）。
 *
 * 文案与判定都在服务端，前端只做三件与样式相关的事：配色、要不要显示、数字怎么说。
 * 抽出来的原因是这三件事要能被单测覆盖——老人端不该出现「红色警告」满天飞，
 * 也不该把「没发现问题」也渲染成一张卡片。
 */

import type { AssessmentQuality } from "./types";

/** ok 正常 / notice 提醒 / alert 需核实 */
export type QualityTone = "ok" | "notice" | "alert";

export function qualityTone(level?: string | null): QualityTone {
  if (level === "suspect") return "alert";
  if (level === "attention") return "notice";
  return "ok";
}

/** 是否值得占一张卡片：没提示就不显示，避免结果页越堆越长 */
export function shouldShowQuality(quality?: AssessmentQuality | null): boolean {
  if (!quality) return false;
  if (!quality.flags || quality.flags.length === 0) return false;
  return qualityTone(quality.level) !== "ok";
}

/**
 * 单条提示的配色。
 *
 * 这里刻意不用红色：`high` 的含义是「建议先核实」，不是「你有病」也不是「作废」。
 * 红框在老人端会被理解成坏消息，所以最高档用琥珀色。
 */
export function flagTone(severity?: string | null): string {
  if (severity === "high") return "border-amber-400 bg-amber-50 text-amber-900";
  if (severity === "medium") return "border-amber-300 bg-amber-50/60 text-amber-900";
  return "border-slate-200 bg-slate-50 text-ink-soft";
}

/** 卡片外框配色，与 level 对应 */
export function qualityCardTone(level?: string | null): string {
  const tone = qualityTone(level);
  if (tone === "alert") return "border-amber-400";
  if (tone === "notice") return "border-amber-300";
  return "border-slate-200";
}

/**
 * 秒数转成人话：老人不看小数点。
 * 65 → 「1 分 5 秒」；0.4 → 「不到 1 秒」。
 */
export function formatSeconds(seconds?: number | null): string {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return "—";
  if (seconds < 1) return "不到 1 秒";
  if (seconds < 60) return `${Math.round(seconds)} 秒`;
  const minutes = Math.floor(seconds / 60);
  const rest = Math.round(seconds - minutes * 60);
  return rest ? `${minutes} 分 ${rest} 秒` : `${minutes} 分`;
}

/**
 * 指标行：只在答过题时给，避免出现「平均每题 — 秒」这种废话。
 */
export function qualityMetricsLine(quality?: AssessmentQuality | null): string {
  if (!quality) return "";
  const metrics = quality.metrics;
  if (!metrics || !metrics.answered) return "";
  const parts = [`已答 ${metrics.answered}/${metrics.total} 题`];
  if (metrics.average_seconds !== null && metrics.average_seconds !== undefined) {
    parts.push(`平均每题 ${formatSeconds(metrics.average_seconds)}`);
  }
  if (metrics.longest_run >= 2) {
    parts.push(`连续同选项最多 ${metrics.longest_run} 题`);
  }
  return parts.join(" · ");
}
