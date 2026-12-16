/**
 * 单题作答时长（A-11、A-13、A-17）。
 *
 * 后端原来只有 `answered_at` 一个时间点，靠相邻差值推「这一题答了多久」。
 * 这条路有两个洞：老人回头改一题，这一行的时间戳就被刷成改答案的时刻，
 * 原来的停留时间没了；断点续填隔天接着答，差值动辄几万秒，平均值被拉平。
 *
 * 所以时长在**前端按题计**：题目显示时记一个起点，交答案时算差值，
 * 随作答一并上报。它测的是「这一题在屏幕上停留了多久」，不是「老人想了多久」——
 * 中间去接了杯水也照样算进去，这是浏览器能测到的极限，报告里要如实这么写。
 *
 * A-13 起扣除朗读与切后台时间；A-17 起同时记下两类暂停各扣了多少（`breakdown()`），
 * 供复核页显示「用时 X（扣除朗读 Y、切后台 Z）」。两者同时成立时，
 * 分项按「切后台优先」归属，分项之和等于总暂停时长，不重复计。
 */

/** 与后端 `MAX_DURATION_MS` 对齐：一题最多记 10 分钟，超出按上限截断。 */
export const MAX_DURATION_MS = 10 * 60 * 1000;

/** 暂停原因。用字符串而不是布尔，是因为「朗读中」与「页面在后台」可能同时成立。 */
export type PauseReason = "speaking" | "hidden" | (string & {});

/** 一段时间区间（毫秒，相对时间轴） */
interface Interval {
  start: number;
  end: number;
}

/** 某一题的净用时与暂停扣除明细（A-17） */
export interface TimerBreakdown {
  /** 净停留毫秒数；测不到为 null */
  netMs: number | null;
  /** 共扣除的暂停毫秒数（朗读与切后台的并集，不含重叠重复） */
  pausedMs: number;
  /** 其中朗读扣除的毫秒数 */
  speakingMs: number;
  /** 其中切到后台扣除的毫秒数 */
  hiddenMs: number;
}

export interface DurationTimer {
  /** 换题时重置起点，暂停原因保持不变（页面还在后台就继续暂停）。 */
  reset(now?: number): void;
  /** 进入暂停。同一原因重复调用不会重复计。 */
  pause(reason: PauseReason, now?: number): void;
  /** 退出某个原因的暂停；全部原因都退出后才继续计时。 */
  resume(reason: PauseReason, now?: number): void;
  /** 到此刻为止的净停留毫秒数；测不到返回 null。 */
  elapsed(now?: number): number | null;
  /** 净停留 + 暂停分项明细（A-17）；测不到时 netMs 为 null。 */
  breakdown(now?: number): TimerBreakdown;
  /** 当前生效的暂停原因，便于排查「为什么这题只有 0 秒」。 */
  pausedReasons(): PauseReason[];
}

/** 重叠归属：切后台优先，其次朗读，其余按出现顺序。 */
const REASON_PRIORITY: PauseReason[] = ["hidden", "speaking"];

function dominantReason(reasons: Set<PauseReason>): PauseReason | null {
  if (reasons.size === 0) return null;
  for (const reason of REASON_PRIORITY) {
    if (reasons.has(reason)) return reason;
  }
  return reasons.values().next().value ?? null;
}

/**
 * 可暂停的计时器（A-13），并记录暂停分项（A-17）。
 *
 * A-11 的计时量的是墙钟：从题目出现到交答案，中间发生什么都算进去。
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
  /** 已结束的各原因暂停区间（用于事后算互斥分项） */
  const closed: { reason: PauseReason; interval: Interval }[] = [];
  /** 仍在暂停中的原因各自的起点 */
  const activeSince = new Map<PauseReason, number>();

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
      closed.length = 0;
      activeSince.clear();
      // 重置时若仍处于暂停（页面在后台切了题），从此刻重新起算暂停，
      // 否则恢复时会把「切题之前」那段也算成暂停，时长被吃掉。
      if (reasons.size > 0) {
        pausedSince = now;
        reasons.forEach((reason) => activeSince.set(reason, now));
      } else {
        pausedSince = null;
      }
    },
    pause(reason, now = Date.now()) {
      if (reasons.has(reason)) return;
      if (reasons.size === 0) pausedSince = now;
      reasons.add(reason);
      activeSince.set(reason, now);
    },
    resume(reason, now = Date.now()) {
      if (!reasons.delete(reason)) return;
      const activeStart = activeSince.get(reason);
      if (activeStart !== undefined && now >= activeStart) {
        closed.push({ reason, interval: { start: activeStart, end: now } });
      }
      activeSince.delete(reason);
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
    breakdown(now = Date.now()) {
      const netMs = this.elapsed(now);
      if (!Number.isFinite(start) || !Number.isFinite(now)) {
        return { netMs, pausedMs: 0, speakingMs: 0, hiddenMs: 0 };
      }
      // 与 elapsed 同一截止时刻：暂停中冻结在暂停起点，不把正在进行的暂停算进去
      const cutoff = pausedSince !== null ? pausedSince : now;
      const intervals: { reason: PauseReason; interval: Interval }[] = [];
      closed.forEach((item) => {
        if (item.interval.start < cutoff) {
          intervals.push({
            reason: item.reason,
            interval: { start: item.interval.start, end: Math.min(item.interval.end, cutoff) },
          });
        }
      });
      activeSince.forEach((activeStart, reason) => {
        if (activeStart < cutoff) {
          intervals.push({ reason, interval: { start: activeStart, end: cutoff } });
        }
      });

      // 把区间边界切成小段，每段归属一个主导原因，保证分项之和 == 总暂停（不重复计）
      const points = Array.from(
        new Set(intervals.flatMap((item) => [item.interval.start, item.interval.end])),
      ).sort((a, b) => a - b);
      const byReason: Record<string, number> = {};
      for (let i = 0; i < points.length - 1; i += 1) {
        const from = points[i];
        const to = points[i + 1];
        if (to <= from) continue;
        const mid = from + (to - from) / 2;
        const active = intervals
          .filter((item) => item.interval.start <= mid && mid < item.interval.end)
          .map((item) => item.reason);
        const reason = dominantReason(new Set(active));
        if (reason) byReason[reason] = (byReason[reason] ?? 0) + (to - from);
      }
      const speakingMs = Math.round(byReason.speaking ?? 0);
      const hiddenMs = Math.round(byReason.hidden ?? 0);
      const pausedMs = Object.values(byReason).reduce((sum, value) => sum + value, 0);
      return { netMs, pausedMs: Math.round(pausedMs), speakingMs, hiddenMs };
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

/**
 * 暂停扣除明细的展示文案（A-17）。
 *
 * 只列出大于 0 的项；都没扣过（或旧数据未记录）返回空串，由调用方不显示。
 * 例：`扣除朗读 8 秒、切后台 2 秒`。
 */
export function formatPauseBreakdown(
  speakingMs?: number | null,
  hiddenMs?: number | null,
): string {
  const parts: string[] = [];
  const speaking = typeof speakingMs === "number" && Number.isFinite(speakingMs) ? speakingMs : 0;
  const hidden = typeof hiddenMs === "number" && Number.isFinite(hiddenMs) ? hiddenMs : 0;
  if (speaking > 0) parts.push(`朗读 ${formatDuration(speaking)}`);
  if (hidden > 0) parts.push(`切后台 ${formatDuration(hidden)}`);
  return parts.length ? `扣除${parts.join("、")}` : "";
}
