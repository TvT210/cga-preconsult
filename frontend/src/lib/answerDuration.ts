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

/** 暂停原因。用字符串而不是布尔，是因为「朗读中」与「页面在后台」可能同时成立。 */
export type PauseReason = "speaking" | "hidden" | (string & {});

export interface DurationTimer {
  /** 换题时重置起点，暂停原因保持不变（页面还在后台就继续暂停）。 */
  reset(now?: number): void;
  /** 进入暂停。同一原因重复调用不会重复计。 */
  pause(reason: PauseReason, now?: number): void;
  /** 退出某个原因的暂停；全部原因都退出后才继续计时。 */
  resume(reason: PauseReason, now?: number): void;
  /** 到此刻为止的净停留毫秒数；测不到返回 null。 */
  elapsed(now?: number): number | null;
  /** 当前生效的暂停原因，便于排查「为什么这题只有 0 秒」。 */
  pausedReasons(): PauseReason[];
}

/**
 * 可暂停的计时器（A-13）。
 *
 * A-11 的 `elapsedMs()` 量的是墙钟：从题目出现到交答案，中间发生什么都算进去。
 * 有两个场景会把这份时长算歪，而且都往「答得快」的方向偏：
 *
 * 1. **系统朗读**：老人按「朗读」听一遍题干与选项，这段时间老人在听、不在答。
 *    一道 30 秒的朗读直接进平均，会把整卷平均拉低到「偏快」区间。
 * 2. **页面切到后台**：接电话、锁屏、换到别的标签页，回来接着答。
 *    浏览器不区分「在答」和「没在看」，墙钟照走。
 *
 * 所以这里改成「净停留」：把暂停区间从总时长里扣掉。用**原因集合**而不是一个
 * 布尔，是因为两个暂停源会同时成立——朗读时切到后台，先结束朗读不能就恢复计时，
 * 页面还在后台。
 *
 * 它仍然不是「老人想了多久」：走神、发呆、跟家属商量都算在里面。
 * 浏览器能测到的极限就在这里，报告里要如实这么写。
 */
export function createTimer(startedAt: number = Date.now()): DurationTimer {
  let start = startedAt;
  let pausedSince: number | null = null;
  let pausedTotal = 0;
  const reasons = new Set<PauseReason>();

  const closePause = (now: number) => {
    if (pausedSince !== null && now >= pausedSince) {
      pausedTotal += now - pausedSince;
    }
    pausedSince = null;
  };

  return {
    reset(now = Date.now()) {
      start = now;
      pausedTotal = 0;
      // 重置时若仍处于暂停（页面在后台切了题），从此刻重新起算暂停，
      // 否则恢复时会把「切题之前」那段也算成暂停，时长被吃掉。
      pausedSince = reasons.size > 0 ? now : null;
    },
    pause(reason, now = Date.now()) {
      if (reasons.has(reason)) return;
      if (reasons.size === 0) pausedSince = now;
      reasons.add(reason);
    },
    resume(reason, now = Date.now()) {
      if (!reasons.delete(reason)) return;
      if (reasons.size === 0) closePause(now);
    },
    elapsed(now = Date.now()) {
      if (!Number.isFinite(start) || !Number.isFinite(now)) return null;
      // 暂停中按「暂停起点」结算：暂停期间无论过多久都不计入
      const end = pausedSince !== null ? pausedSince : now;
      const delta = end - start - pausedTotal;
      if (!Number.isFinite(delta) || delta < 0) return null;
      return Math.min(Math.round(delta), MAX_DURATION_MS);
    },
    pausedReasons() {
      return [...reasons];
    },
  };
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
