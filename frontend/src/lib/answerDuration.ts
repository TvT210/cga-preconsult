/**
 * 单题作答时长（A-11）。
 *
 * 后端原来只有 `answered_at` 一个时间点，靠相邻差值推「这一题答了多久」。
 * 这条路有两个洞：老人回头改一题，这一行的时间戳就被刷成改答案的时刻，
 * 原来的停留时间没了；断点续填隔天接着答，差值动辄几万秒，平均值被拉平。
 *
 * 所以时长在**前端按题计**：题目显示时记一个起点，交答案时算差值，
 * 随作答一并上报。它测的是「这一题在屏幕上停留了多久」，不是「老人想了多久」——
 * 中间去接了杯水也照样算进去，这是浏览器能测到的极限，报告里要如实这么写。
 */

/** 与后端 `MAX_DURATION_MS` 对齐：一题最多记 10 分钟，超出按上限截断。 */
export const MAX_DURATION_MS = 10 * 60 * 1000;

/**
 * 起点到现在的毫秒数。
 *
 * 起点缺失、时钟回拨（`now < startedAt`）、非有限值一律返回 `null`，
 * 表示「没测到」——不能返回 0，0 在质量校验里等于「秒答」，会凭空造出一条异常。
 */
export function elapsedMs(
  startedAt: number | null | undefined,
  now: number = Date.now(),
): number | null {
  if (startedAt === null || startedAt === undefined) return null;
  if (!Number.isFinite(startedAt) || !Number.isFinite(now)) return null;
  const delta = now - startedAt;
  if (!Number.isFinite(delta) || delta < 0) return null;
  return Math.min(Math.round(delta), MAX_DURATION_MS);
}

/** 展示用：毫秒 → 「12 秒」/「1 分 05 秒」，只给复核页与测试看。 */
export function formatDuration(ms?: number | null): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms) || ms < 0) return "未记录";
  const seconds = Math.round(ms / 1000);
  if (seconds < 1) return "不到 1 秒";
  if (seconds < 60) return `${seconds} 秒`;
  const minutes = Math.floor(seconds / 60);
  const rest = seconds % 60;
  return rest ? `${minutes} 分 ${String(rest).padStart(2, "0")} 秒` : `${minutes} 分`;
}
