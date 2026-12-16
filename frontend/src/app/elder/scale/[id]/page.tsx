"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { api, downloadAssessmentEvidence, fetchAssessmentQuality } from "@/lib/api";
import { useCurrentUser } from "@/lib/useCurrentUser";
import { assessmentStatusLabel } from "@/lib/format";
import { createTimer } from "@/lib/answerDuration";
import { applicableQuestions, buildFacts } from "@/lib/conditions";
import {
  extractVoiceNumber,
  matchVoiceOption,
  matchVoiceOptions,
} from "@/lib/voiceAnswer";
import {
  proxyNameError,
  sessionResponder,
  type AnswerSource,
} from "@/lib/responder";
import {
  flagTone,
  qualityCardTone,
  qualityMetricsLine,
  shouldShowQuality,
} from "@/lib/qualityView";
import type {
  AnswerValue,
  AssessmentAnswer,
  AssessmentFinishResult,
  AssessmentQuality,
  AssessmentSession,
  DispatchedBranch,
  Paged,
  ScaleDetail,
  ScaleQuestion,
  ScaleScore,
} from "@/lib/types";
import { BigButton } from "@/components/BigButton";
import { EmptyState, ErrorState, LoadingState } from "@/components/ErrorState";
import { useAssistContext } from "@/components/ElderDock";
import { QuestionCard } from "@/components/QuestionCard";
import { useToast } from "@/components/Toast";
import { VoiceBar } from "@/components/VoiceBar";

/** 跳过本题的原因选项（适老化大按钮） */
const SKIP_REASONS = [
  "暂时不方便回答",
  "记不清了",
  "不会回答",
  "其他原因",
];

interface AnswerEntry {
  value: AnswerValue;
  measured?: number;
}

/** 计算单题作答文本与分值，用于结论回溯 */
function scoreForQuestion(
  question: ScaleQuestion,
  entry: AnswerEntry | undefined,
): { text: string; score: number | null } {
  const options = question.options ?? [];
  const recorded =
    entry?.measured !== undefined && entry?.measured !== null
      ? Number(entry.measured)
      : null;
  const selected = entry?.value === null || entry?.value === undefined
    ? ""
    : Array.isArray(entry.value)
      ? entry.value.map((v) => String(v)).join("、")
      : String(entry.value);

  if (recorded === null && !selected) {
    return { text: "未作答", score: null };
  }

  // 实测分档题：显示「实测值（落入档位）」，避免把秒数误读成分值
  if (question.banded_input) {
    const unit = question.unit ?? "";
    if (recorded !== null) {
      const band = options.find((option) => {
        if (option.min === undefined && option.max === undefined) return false;
        const low = option.min ?? Number.NEGATIVE_INFINITY;
        const high = option.max ?? Number.POSITIVE_INFINITY;
        return recorded >= low && recorded <= high;
      });
      const label = band?.label ?? "未落入任何分档区间，需人工核对";
      return {
        text: `实测 ${recorded}${unit}（${label}）`,
        score: band?.score ?? null,
      };
    }
    const fallback = options.find((option) => option.value === selected);
    return { text: fallback?.label ?? selected, score: fallback?.score ?? null };
  }

  if (question.input_type === "number") {
    return {
      text: `${selected || recorded}${question.unit ?? ""}`,
      score: null,
    };
  }
  if (question.input_type === "multi") {
    const picked = Array.isArray(entry?.value)
      ? entry.value.map((v) => String(v))
      : selected
        ? selected.split(",")
        : [];
    if (!picked.length) return { text: "未作答", score: null };
    const labels = picked.map(
      (v) => options.find((option) => option.value === v)?.label ?? v,
    );
    const score = picked.reduce(
      (sum, v) => sum + (options.find((option) => option.value === v)?.score ?? 0),
      0,
    );
    return { text: labels.join("、"), score };
  }
  const matched = options.find((option) => option.value === String(entry?.value));
  return {
    text: matched?.label ?? String(entry?.value ?? ""),
    score: matched?.score ?? null,
  };
}

/** 实测分档题是否已作答：填了数值或选了兜底选项都算 */
function isAnswered(entry: AnswerEntry | undefined): boolean {
  if (!entry) return false;
  if (entry.measured !== undefined && entry.measured !== null) return true;
  if (Array.isArray(entry.value)) return entry.value.length > 0;
  return !(entry.value === null || entry.value === undefined || entry.value === "");
}

export default function ElderScalePage() {
  const params = useParams<{ id: string | string[] }>();
  const router = useRouter();
  const toast = useToast();
  const { user } = useCurrentUser();
  const { setAssistContext } = useAssistContext();

  // 路由参数为量表编码，服务端按「患者 + 量表」恢复进度实现断点续填
  const scaleCode = Array.isArray(params.id) ? params.id[0] : params.id;

  const [scale, setScale] = useState<ScaleDetail | null>(null);
  const [session, setSession] = useState<AssessmentSession | null>(null);
  const [questions, setQuestions] = useState<ScaleQuestion[]>([]);
  const [answers, setAnswers] = useState<Record<string, AnswerEntry>>({});
  const [index, setIndex] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<AssessmentFinishResult | null>(null);
  const [proxyMode, setProxyMode] = useState(false);
  const [proxyName, setProxyName] = useState("");
  const [proxyRelation, setProxyRelation] = useState("");
  const [skipOpen, setSkipOpen] = useState(false);
  // 一步一屏：跳过/暂停/代答设置默认收起，减少同屏元素
  const [moreOpen, setMoreOpen] = useState(false);
  const [savingEvidence, setSavingEvidence] = useState(false);
  // 采集质量画像：出分后单独拉取，失败按「无提示」处理，不影响出分展示
  const [quality, setQuality] = useState<AssessmentQuality | null>(null);

  // patient_id 保持后端原样（整数主键）：请求体按原类型发送
  const patientId = user?.patient_id ?? null;

  /** 加载量表与会话（断点续填） */
  const bootstrap = useCallback(async () => {
    if (patientId === null || patientId === "") {
      setError("当前账号没有绑定老人档案，请联系工作人员。");
      setLoading(false);
      return;
    }
    setLoading(true);
    setError("");
    try {
      const detail = await api.get<ScaleDetail>(
        `/scales/${encodeURIComponent(scaleCode)}`,
      );
      setScale(detail);

      const listPayload = await api.get<
        AssessmentSession[] | Paged<AssessmentSession>
      >("/assessments", {
        patient_id: patientId,
        scale_code: scaleCode,
        status: "in_progress",
      });
      const ongoing = Array.isArray(listPayload)
        ? listPayload[0]
        : (listPayload?.items ?? [])[0];

      const active = ongoing
        ? ongoing
        : await api.post<AssessmentSession>("/assessments", {
            patient_id: patientId,
            scale_code: scaleCode,
            mode: "patient",
            ...(proxyMode && proxyName
              ? { proxy_name: proxyName, proxy_relation: proxyRelation }
              : {}),
          });

      const sessionDetail = await api.get<AssessmentSession>(
        `/assessments/${active.id}`,
      );
      setSession(sessionDetail);

      const flatQuestions = (detail.sections ?? []).flatMap(
        (section) => section.questions ?? [],
      );
      const sessionQuestions =
        sessionDetail.questions && sessionDetail.questions.length
          ? sessionDetail.questions
          : flatQuestions;
      const allQuestions = sessionQuestions.length ? sessionQuestions : flatQuestions;
      setQuestions(allQuestions);

      const restored: Record<string, AnswerEntry> = {};
      (sessionDetail.answers ?? []).forEach((answer: AssessmentAnswer) => {
        if (!answer?.question_code) return;
        restored[answer.question_code] = {
          value: answer.value ?? null,
          measured: answer.measured,
        };
      });
      setAnswers(restored);

      // 恢复到服务端记录的当前题目。
      // 注意必须在「已按 when 过滤」的可见题目里找位置：服务端记录的下一题可能是
      // 分流后不适用的题（如未插管的 B15-03），按全量列表定位会错位。
      const current = sessionDetail.current_question;
      const currentCode =
        typeof current === "string"
          ? current
          : current && typeof current === "object"
            ? (current as ScaleQuestion).code
            : undefined;
      if (currentCode) {
        const visible = applicableQuestions(allQuestions, buildFacts(allQuestions, restored));
        const position = visible.findIndex(
          (question) => question.code === currentCode,
        );
        if (position >= 0) setIndex(position);
      }
      if (sessionResponder(sessionDetail) === "proxy") {
        setProxyMode(true);
        setProxyName(sessionDetail.proxy?.proxy_name ?? "");
        setProxyRelation(sessionDetail.proxy?.proxy_relation ?? "");
        // 续填代答会话时把「其他操作」展开，让代答人看到自己是谁在答
        setMoreOpen(true);
      }
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "暂时无法打开该评估，请稍后重试或联系工作人员。",
      );
    } finally {
      setLoading(false);
    }
    // 仅在量表与患者变化时重新载入；代答信息在提交作答时逐题携带
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [patientId, scaleCode]);

  useEffect(() => {
    void bootstrap();
  }, [bootstrap]);

  // 按题库 `when` 过滤：只保留当前作答路径下适用的题目（分流题不适用时整题隐藏）。
  // 计分仍由后端按同一套 `when` 把关，这里只影响「问哪些题」。
  const facts = useMemo(() => buildFacts(questions, answers), [questions, answers]);
  const visibleQuestions = useMemo(
    () => applicableQuestions(questions, facts),
    [questions, facts],
  );

  // 作答改变后可见题数可能变少（如把「插管」改成「未插管」），把停留位置收回范围内
  useEffect(() => {
    setIndex((prev) => Math.min(prev, Math.max(0, visibleQuestions.length - 1)));
  }, [visibleQuestions.length]);

  const currentQuestion = visibleQuestions[index];
  const currentEntry = currentQuestion ? answers[currentQuestion.code] : undefined;

  /**
   * 本题的**净停留时长**（A-11 起算、A-13 起扣暂停）。
   *
   * 用 ref 而不是 state：每次切换题目都要重置起点，但重置本身不该触发重渲染。
   * 只有「题换了」才重置——同一题重渲染（语音听写、忙碌态切换）不能把计时清零，
   * 否则答得慢的题会被记成答得快。
   *
   * 两段不计入：系统朗读（老人在听，不在答）、页面切到后台（没在看屏幕）。
   * 扣掉之后这个数才接近「老人面对这道题的实际用时」，质量校验拿它判「答得快」
   * 才不会把「听了两遍题干」算成秒答。
   */
  const timerRef = useRef(createTimer());
  const currentCode = currentQuestion?.code;
  useEffect(() => {
    timerRef.current.reset();
  }, [currentCode]);

  // 页面切到后台（接电话、锁屏、换标签页）时暂停；回来再继续
  useEffect(() => {
    const onVisibility = () => {
      if (document.hidden) timerRef.current.pause("hidden");
      else timerRef.current.resume("hidden");
    };
    onVisibility();
    document.addEventListener("visibilitychange", onVisibility);
    return () => document.removeEventListener("visibilitychange", onVisibility);
  }, []);

  // 朗读期间同样不算作答时间
  const handleSpeakingChange = useCallback((speaking: boolean) => {
    if (speaking) timerRef.current.pause("speaking");
    else timerRef.current.resume("speaking");
  }, []);
  const answeredCount = visibleQuestions.filter((question) =>
    isAnswered(answers[question.code]),
  ).length;

  // 吸底条「呼叫工作人员」需要知道卡在哪一题，医护到床边才不用重新找
  useEffect(() => {
    if (!session || !currentQuestion) return;
    const sessionId = Number(session.id);
    setAssistContext(
      Number.isFinite(sessionId)
        ? { sessionId, questionCode: currentQuestion.code }
        : { questionCode: currentQuestion.code },
    );
  }, [session, currentQuestion, setAssistContext]);
  useEffect(() => () => setAssistContext(null), [setAssistContext]);

  /** 朗读内容：题目 + 白话解释 + 选项 + 实测施测提示 */
  const speechText = useMemo(() => {
    if (!currentQuestion) return "";
    const parts = [currentQuestion.text];
    if (currentQuestion.plain_text) parts.push(currentQuestion.plain_text);
    if (currentQuestion.banded_input) {
      parts.push(
        currentQuestion.unit_hint ??
          "这道题由工作人员陪同完成，测完把数值填进来就行。",
      );
      const bands = (currentQuestion.options ?? []).filter(
        (option) => option.min !== undefined || option.max !== undefined,
      );
      if (bands.length) parts.push("可选答案：" + bands.map((o) => o.label).join("；"));
    } else if (currentQuestion.options?.length) {
      parts.push("可选答案：" + currentQuestion.options.map((o) => o.label).join("；"));
    }
    if (currentQuestion.unit) parts.push(`单位：${currentQuestion.unit}`);
    return parts.join("。");
  }, [currentQuestion]);

  /** 语音条的提示语：说清「这道题可以怎么答」 */
  const voiceHint = useMemo(() => {
    if (!currentQuestion) return undefined;
    if (currentQuestion.banded_input) return "直接说测得的数值就行，例如「十二秒」。";
    if (currentQuestion.input_type === "number") {
      return currentQuestion.unit
        ? `直接说数字，例如「二十${currentQuestion.unit}」。`
        : "直接说数字就行。";
    }
    if (currentQuestion.input_type === "multi") {
      return "可以一次说几项，例如「能自己吃饭、能自己走路」，说完会自动选上。";
    }
    return "可以说「第 2 个」，也可以直接说选项原文。";
  }, [currentQuestion]);

  /**
   * 语音作答：把说出的话落到当前题上。
   *
   * 只在识别**定稿**时写入——半句话就落答案，老人改口时容易留下错的分值。
   * 匹配不上就提示重说，绝不猜一个接近的选项（那是会算进总分的）。
   */
  const applyVoiceAnswer = useCallback(
    (text: string) => {
      if (!currentQuestion) return;
      const code = currentQuestion.code;

      if (currentQuestion.input_type === "number" || currentQuestion.banded_input) {
        const value = extractVoiceNumber(text);
        if (value === null) {
          toast(`没听清数字「${text}」，可以说「十二秒」或「二十」。`, "warning");
          return;
        }
        if (currentQuestion.banded_input) {
          // 实测分档题说出的数值是「实测值」，须交给服务端落档，不能当选项值
          setAnswers((prev) => ({ ...prev, [code]: { value: null, measured: value } }));
          toast(`已记下实测值 ${value}${currentQuestion.unit ?? ""}。`, "success");
          return;
        }
        setAnswers((prev) => ({
          ...prev,
          [code]: { ...(prev[code] ?? { value: null }), value },
        }));
        toast(`已填入 ${value}${currentQuestion.unit ?? ""}。`, "success");
        return;
      }

      const options = currentQuestion.options ?? [];
      if (!options.length) return;

      if (currentQuestion.input_type === "multi") {
        const matches = matchVoiceOptions(text, options);
        if (!matches.length) {
          toast(`没听清「${text}」，可以点选项，或说出选项原文。`, "warning");
          return;
        }
        const picked = matches.map((match) => match.option.value);
        setAnswers((prev) => {
          const current = prev[code]?.value;
          const existing = Array.isArray(current) ? current.map(String) : [];
          const merged = [...existing];
          picked.forEach((value) => {
            if (!merged.includes(value)) merged.push(value);
          });
          return { ...prev, [code]: { value: merged } };
        });
        toast(`已选上：${matches.map((match) => match.option.label).join("、")}。`, "success");
        return;
      }

      const match = matchVoiceOption(text, options);
      if (!match) {
        toast(`没听清「${text}」，可以说「第 2 个」或选项原文。`, "warning");
        return;
      }
      setAnswers((prev) => ({ ...prev, [code]: { value: match.option.value } }));
      toast(
        `已选：${match.option.label}${match.confidence === "high" ? "" : "（说的不是这个就点一下改）"}。`,
        match.confidence === "high" ? "success" : "info",
      );
    },
    [currentQuestion, toast],
  );

  const buildAnswerBody = useCallback(
    (question: ScaleQuestion, entry: AnswerEntry) => {
      const body: Record<string, unknown> = {
        question_code: question.code,
        value: entry.value,
        // 逐题声明来源（A-5）：家属代答只作用于之后的题，
        // 之前本人答的题不能被一并算成代答，否则复核分不清哪些是转述。
        answer_source: proxyMode ? "proxy" : "self",
      };
      if (entry.measured !== undefined) body.measured = entry.measured;
      // 单题停留时长：拍照留痕用，答得快不快看它，不看时间戳。
      // 暂停明细（A-17）一起上报：复核页要能显示「用时 X，扣除朗读 Y、切后台 Z」。
      const spent = timerRef.current.breakdown();
      if (spent.netMs !== null) {
        body.duration_ms = spent.netMs;
        if (spent.speakingMs > 0) body.speaking_ms = spent.speakingMs;
        if (spent.hiddenMs > 0) body.hidden_ms = spent.hiddenMs;
      }
      if (proxyMode) {
        body.proxy_flag = true;
        body.answered_by = proxyName.trim() || "家属";
      }
      return body;
    },
    [proxyMode, proxyName],
  );

  /**
   * 把代答状态同步到会话（A-5）。
   *
   * 只在本地记住开关是不够的：换设备续填时会话仍是「本人自答」，
   * 复核页就看不到这份问卷其实是家属答的。服务端要求代答必须有姓名，
   * 所以姓名没填时先不调用，等填完再同步。
   */
  const syncResponder = useCallback(
    async (responder: AnswerSource, name: string, relation: string) => {
      if (!session) return;
      if (responder === "proxy" && !name.trim()) return;
      // 没变化就不发请求：姓名输入框每次失焦都会触发一次，
      // 无谓的 PATCH 会在审计日志里堆出一串重复记录。
      const unchanged =
        (session.responder ?? "self") === responder &&
        (responder !== "proxy" ||
          ((session.proxy?.proxy_name ?? "") === name.trim() &&
            (session.proxy?.proxy_relation ?? "") === relation.trim()));
      if (unchanged) return;
      try {
        const updated = await api.patch<AssessmentSession>(
          `/assessments/${session.id}/responder`,
          {
            responder,
            ...(responder === "proxy"
              ? { proxy_name: name.trim(), proxy_relation: relation.trim() }
              : {}),
          },
        );
        setSession((prev) => (prev ? { ...prev, ...updated } : updated));
      } catch {
        /* 错误提示已由 api 层统一处理，保持本地状态不变 */
      }
    },
    [session],
  );

  const handleProxyToggle = useCallback(
    (checked: boolean) => {
      setProxyMode(checked);
      // 打开代答时姓名可能还是空的，交给姓名输入框 blur 时同步
      if (!checked) void syncResponder("self", proxyName, proxyRelation);
    },
    [proxyName, proxyRelation, syncResponder],
  );

  const saveAnswer = useCallback(
    async (question: ScaleQuestion, entry: AnswerEntry) => {
      if (!session) return false;
      const responder: AnswerSource = proxyMode ? "proxy" : "self";
      const invalid = proxyNameError(responder, proxyName);
      if (invalid) {
        toast(invalid, "warning");
        return false;
      }
      setBusy(true);
      try {
        await api.post(`/assessments/${session.id}/answers`, buildAnswerBody(question, entry));
        setAnswers((prev) => ({ ...prev, [question.code]: entry }));
        return true;
      } catch {
        return false;
      } finally {
        setBusy(false);
      }
    },
    [session, buildAnswerBody, proxyMode, proxyName, toast],
  );

  const finishAssessment = useCallback(async () => {
    if (!session) return;
    setBusy(true);
    try {
      const finishResult = await api.post<AssessmentFinishResult>(
        `/assessments/${session.id}/finish`,
      );
      setResult(finishResult);
      // 出分之后再查质量：两个请求互不依赖，质量查不到也不该让结果页空着
      setQuality(await fetchAssessmentQuality(session.id));
    } catch {
      /* 错误提示已由 api 层统一处理 */
    } finally {
      setBusy(false);
    }
  }, [session]);

  /**
   * 保存本次作答记录（CSV 明细）。
   *
   * 为什么要给老人这个按钮：报告是结论，明细才是「我当时到底答了什么」。老人或家属
   * 想留着核对、或者换个医院再看时，报告未必生成，明细必须能独立拿到。
   */
  const saveEvidence = useCallback(async () => {
    if (!session) return;
    setSavingEvidence(true);
    try {
      const today = new Date();
      const stamp = `${today.getFullYear()}${String(today.getMonth() + 1).padStart(2, "0")}${String(
        today.getDate(),
      ).padStart(2, "0")}`;
      const scaleName = scale?.name ?? session.scale_code;
      await downloadAssessmentEvidence(session.id, `作答记录_${scaleName}_${stamp}.csv`);
      toast("作答记录已保存，请在下载文件夹中查看。", "success");
    } catch {
      /* 错误提示已由 api 层统一处理 */
    } finally {
      setSavingEvidence(false);
    }
  }, [session, scale, toast]);

  /**
   * 推进到下一道可见题。
   *
   * 不能用 `index + 1` 直接推进：答完分流题后可见题目集合会变（B.15 选「未插管」
   * 后插管项消失，B.18 初筛出现阳性后终筛项才出现），此时下标会错位。
   * 这里先用「作答后的答案」重算可见列表，再按题目编码定位下一题。
   *
   * @returns false 表示当前已是最后一题，调用方应结束评估
   */
  const advanceToNext = useCallback(
    (code: string, nextAnswers: Record<string, AnswerEntry>): boolean => {
      const nextVisible = applicableQuestions(questions, buildFacts(questions, nextAnswers));
      const position = nextVisible.findIndex((question) => question.code === code);
      if (position < 0) {
        setIndex(0);
        return true;
      }
      if (position >= nextVisible.length - 1) return false;
      setIndex(position + 1);
      return true;
    },
    [questions],
  );

  const handleNext = useCallback(async () => {
    if (!currentQuestion || !session) return;
    const entry = answers[currentQuestion.code];
    // 实测分档题只填数值时 value 为 null，不能据此判为未作答
    if (!isAnswered(entry)) {
      toast("请先选择答案，或点「跳过本题」。", "warning");
      return;
    }
    const saved = await saveAnswer(currentQuestion, entry);
    if (!saved) return;

    const nextAnswers = { ...answers, [currentQuestion.code]: entry };
    if (!advanceToNext(currentQuestion.code, nextAnswers)) {
      await finishAssessment();
    }
  }, [
    currentQuestion,
    session,
    answers,
    saveAnswer,
    finishAssessment,
    advanceToNext,
    toast,
  ]);

  const handleSkip = useCallback(
    async (reason: string) => {
      if (!currentQuestion || !session) return;
      // 跳过也是作答行为：家属说「记不清了」与老人自己说不是一回事，缺项同样要标来源
      const responder: AnswerSource = proxyMode ? "proxy" : "self";
      const invalid = proxyNameError(responder, proxyName);
      if (invalid) {
        toast(invalid, "warning");
        return;
      }
      setBusy(true);
      try {
        const spent = timerRef.current.breakdown();
        await api.post(`/assessments/${session.id}/skip`, {
          question_code: currentQuestion.code,
          reason,
          answer_source: responder,
          // 秒跳和想了一会儿才放弃，复核时是两种情形，跳过也留时长与暂停明细
          ...(spent.netMs !== null ? { duration_ms: spent.netMs } : {}),
          ...(spent.speakingMs > 0 ? { speaking_ms: spent.speakingMs } : {}),
          ...(spent.hiddenMs > 0 ? { hidden_ms: spent.hiddenMs } : {}),
          ...(responder === "proxy"
            ? { proxy_flag: true, answered_by: proxyName.trim() }
            : {}),
        });
        setSkipOpen(false);
        // 跳过的题目没有取值，适用条件不变，可见集合与当前一致
        if (!advanceToNext(currentQuestion.code, answers)) {
          await finishAssessment();
        }
      } catch {
        /* 错误提示已由 api 层统一处理 */
      } finally {
        setBusy(false);
      }
    },
    [currentQuestion, session, answers, advanceToNext, finishAssessment, proxyMode, proxyName, toast],
  );

  const handlePause = useCallback(async () => {
    if (currentQuestion) {
      const entry = answers[currentQuestion.code];
      if (isAnswered(entry)) {
        await saveAnswer(currentQuestion, entry);
      }
    }
    // 代答状态随进度一并落库：否则换设备续填时会话又变回「本人自答」
    await syncResponder(proxyMode ? "proxy" : "self", proxyName, proxyRelation);
    toast("已暂停并保存进度，下次可以继续填写。", "success");
    router.push("/elder");
  }, [
    currentQuestion,
    answers,
    saveAnswer,
    syncResponder,
    proxyMode,
    proxyName,
    proxyRelation,
    router,
    toast,
  ]);

  /* ------------------------------ 判读结果 ------------------------------ */

  if (loading) {
    return (
      <div className="space-y-5">
        <LoadingState label="正在打开评估问卷…" />
      </div>
    );
  }

  if (error) {
    return <ErrorState message={error} onRetry={() => void bootstrap()} />;
  }

  if (result) {
    const score = result.scores?.[0];
    return (
      <div className="space-y-6">
        <h1 className="text-elder-2xl font-bold text-ink">评估结果</h1>
        <ResultPanel
          score={score}
          result={result}
          scale={scale}
          answers={answers}
          questions={visibleQuestions}
          quality={quality}
        />
        <div className="flex flex-wrap gap-3">
          <Link href="/elder">
            <BigButton size="lg">返回首页</BigButton>
          </Link>
          <Link href="/elder/report">
            <BigButton variant="secondary" size="lg">
              查看我的报告
            </BigButton>
          </Link>
          <BigButton
            variant="ghost"
            size="lg"
            loading={savingEvidence}
            onClick={() => void saveEvidence()}
          >
            保存作答记录
          </BigButton>
        </div>
        <p className="text-elder-sm text-ink-soft">
          保存后会得到一份逐题明细（表格文件），记录每道题答了什么、得了多少分，
          需要核对或换医院就诊时可以带上。
        </p>
      </div>
    );
  }

  if (!scale || !session || !currentQuestion) {
    return (
      <EmptyState message="该量表暂无可填写的题目，或本次评估没有需要您回答的项目。" />
    );
  }

  const percent = visibleQuestions.length
    ? Math.round((index / visibleQuestions.length) * 100)
    : 0;

  return (
    <div className="space-y-4">
      {/* 顶部只留身份与进度：量表说明与标准依据移入「其他操作」，一屏一题 */}
      <header className="card card-pad space-y-3">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h1 className="text-elder-xl font-bold text-ink">{scale.name}</h1>
          <span className="text-elder font-semibold text-ink-soft">
            第 {index + 1} 题 / 共 {visibleQuestions.length} 题
          </span>
        </div>
        <div className="h-4 w-full overflow-hidden rounded-full bg-slate-200">
          <div
            className="h-full rounded-full bg-medical-700 transition-all"
            style={{ width: `${percent}%` }}
            role="progressbar"
            aria-valuenow={percent}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-label="答题进度"
          />
        </div>
        <p className="text-elder text-ink-soft">
          已作答 {answeredCount} 题
          {scale.standard_ref ? ` · 依据 ${scale.standard_ref}` : ""}
        </p>
        {session.status && session.status !== "in_progress" ? (
          <p className="text-elder text-ink-soft">
            当前会话状态：{assessmentStatusLabel(session.status)}
          </p>
        ) : null}
        {proxyMode && proxyName.trim() ? (
          <p className="rounded-xl border-2 border-amber-300 bg-amber-50 px-4 py-3 text-elder font-semibold text-amber-900">
            本次由 {proxyName.trim()}
            {proxyRelation.trim() ? `（${proxyRelation.trim()}）` : ""} 代答，
            工作人员复核时会看到这个标记。
          </p>
        ) : null}
      </header>

      <VoiceBar
        speechText={speechText}
        sticky
        allowInput
        inputHint={voiceHint}
        onSpeakingChange={handleSpeakingChange}
        onTranscript={(text, final) => {
          // 半句话不落答案：等识别定稿再写，避免老人改口时留下错的分值
          if (final) applyVoiceAnswer(text);
        }}
      />

      <QuestionCard
        question={currentQuestion}
        index={index + 1}
        total={visibleQuestions.length}
        value={currentEntry?.value ?? null}
        measured={currentEntry?.measured}
        isProxy={proxyMode}
        onChange={(value, measured) => {
          setAnswers((prev) => ({
            ...prev,
            [currentQuestion.code]: { value, measured },
          }));
        }}
      />

      {/* 主操作：一屏只留两个动作，其余收进「其他操作」 */}
      <section className="card card-pad no-print">
        <div className="grid gap-3 sm:grid-cols-2">
          <BigButton
            variant="secondary"
            size="lg"
            disabled={index === 0 || busy}
            onClick={() => setIndex((prev) => Math.max(0, prev - 1))}
          >
            上一题
          </BigButton>
          <BigButton
            size="lg"
            disabled={busy}
            loading={busy && index === visibleQuestions.length - 1}
            onClick={() => void handleNext()}
          >
            {index >= visibleQuestions.length - 1 ? "完成评估" : "下一题"}
          </BigButton>
        </div>
      </section>

      <BigButton
        variant="ghost"
        size="lg"
        fullWidth
        className="no-print"
        aria-expanded={moreOpen}
        onClick={() => setMoreOpen((prev) => !prev)}
      >
        {moreOpen ? "收起其他操作" : "其他操作：跳过、暂停、家属代答"}
      </BigButton>

      {moreOpen ? (
        <section className="card card-pad space-y-5 no-print">
          <div>
            <h2 className="text-elder-lg font-semibold text-ink">跳过本题或暂停</h2>
            <div className="mt-3 grid gap-3 sm:grid-cols-2">
              <BigButton
                variant="warning"
                size="lg"
                disabled={busy}
                onClick={() => setSkipOpen(true)}
              >
                跳过本题
              </BigButton>
              <BigButton
                variant="ghost"
                size="lg"
                disabled={busy}
                onClick={() => void handlePause()}
              >
                暂停并退出
              </BigButton>
            </div>
            <p className="mt-2 text-elder text-ink-mute">
              跳过的题会记为缺项，由工作人员复核时补充确认。可以随时暂停退出，
              进度会自动保存，下次进入可继续填写。
            </p>
          </div>

          <div className="space-y-3 border-t border-slate-200 pt-4">
            <h2 className="text-elder-lg font-semibold text-ink">家属代答</h2>
            <label className="flex min-h-btn items-center gap-3 text-elder font-semibold text-ink">
              <input
                type="checkbox"
                className="h-7 w-7"
                checked={proxyMode}
                onChange={(event) => handleProxyToggle(event.target.checked)}
              />
              由家属代答
            </label>
            <p className="text-elder text-ink-mute">
              只有之后填写的题目会标记为代答，之前自己答的保持不变。
            </p>
            {proxyMode ? (
              <div className="grid gap-4 sm:grid-cols-2">
                <div>
                  <label className="field-label" htmlFor="proxy-name">
                    代答人姓名
                  </label>
                  <input
                    id="proxy-name"
                    className="field-input"
                    value={proxyName}
                    onChange={(event) => setProxyName(event.target.value)}
                    // 姓名填完才同步：服务端不接受「代答但不知道谁答的」
                    onBlur={() => void syncResponder("proxy", proxyName, proxyRelation)}
                    placeholder="请填写代答人姓名"
                  />
                </div>
                <div>
                  <label className="field-label" htmlFor="proxy-relation">
                    与老人关系
                  </label>
                  <input
                    id="proxy-relation"
                    className="field-input"
                    value={proxyRelation}
                    onChange={(event) => setProxyRelation(event.target.value)}
                    onBlur={() => void syncResponder("proxy", proxyName, proxyRelation)}
                    placeholder="如：女儿、儿子、护工"
                  />
                </div>
              </div>
            ) : null}
          </div>

          <div className="space-y-1 border-t border-slate-200 pt-4 text-elder text-ink-mute">
            <p>
              所属维度：{scale.dimension} · 采集方式：{scale.method}
            </p>
            <p>本次需回答 {visibleQuestions.length} 题，题目会随前面的回答自动调整。</p>
          </div>
        </section>
      ) : null}

      {skipOpen ? (
        <div
          className="no-print fixed inset-0 z-40 flex items-center justify-center bg-black/40 px-4"
          role="dialog"
          aria-modal="true"
          aria-label="选择跳过原因"
        >
          <div className="card card-pad w-full max-w-xl space-y-4">
            <h2 className="text-elder-xl font-semibold text-ink">这道题先跳过</h2>
            <p className="text-elder text-ink-soft">
              跳过的题目会记为缺项，由工作人员在复核时补充确认。
            </p>
            <div className="space-y-3">
              {SKIP_REASONS.map((reason) => (
                <BigButton
                  key={reason}
                  variant="secondary"
                  size="lg"
                  fullWidth
                  disabled={busy}
                  onClick={() => void handleSkip(reason)}
                >
                  {reason}
                </BigButton>
              ))}
              <BigButton
                variant="ghost"
                size="lg"
                fullWidth
                onClick={() => setSkipOpen(false)}
              >
                返回本题
              </BigButton>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}

/** 判读结果面板：总分、等级、结论、阳性项与逐题依据 */
/** 派发条目的一句话状态说明：让老人清楚「为什么多了这份量表」 */
function followupStatusText(item: DispatchedBranch): string {
  if (item.status === "skipped") {
    switch (item.skip_reason) {
      case "cycle":
        return "这次评估里已经包含这项内容，不用再重复做。";
      case "no_questions":
        return "这份量表的题目还在补录，暂时做不了。";
      case "scale_missing":
        return "题库里暂时没有这份量表。";
      case "duplicate":
        return "和其他推荐重复，已经合并。";
      default:
        return "这次先不安排。";
    }
  }
  if (item.status === "reused") {
    return item.session_status === "finished"
      ? "这份量表你已经做完了，可以随时回看结果。"
      : "你之前开始填过这份量表，还没填完。";
  }
  return "已为你备好这份量表，想做的时候点下面就能开始。";
}

function ResultPanel({
  score,
  result,
  scale,
  answers,
  questions,
  quality,
}: {
  score?: ScaleScore;
  result: AssessmentFinishResult;
  scale: ScaleDetail | null;
  answers: Record<string, AnswerEntry>;
  questions: ScaleQuestion[];
  /** 采集质量画像，可能为 null（接口失败或还没返回） */
  quality?: AssessmentQuality | null;
}) {
  // 逐题回溯只列本次路径上实际问过的题：分流后不适用的题（未插管时的通气项、
  // 初筛全阴时的终筛项）没有作答也不是缺项，列出来只会让老人误以为漏填。
  const list = questions;

  // 分支派发回执优先；旧数据没有 dispatched 时回退成纯建议列表
  const followups: DispatchedBranch[] = result.dispatched?.length
    ? result.dispatched
    : (result.branches ?? []).map((branch) => ({
        branch_code: branch.branch_code ?? branch.target_scale,
        source_scale: scale?.code ?? "",
        target_scale: branch.target_scale,
        reason: branch.reason,
        status: "dispatched" as const,
        skip_reason: "" as const,
        session_id: null,
        session_status: "",
      }));

  return (
    <div className="space-y-5">
      <section className="card card-pad space-y-3">
        <h2 className="text-elder-xl font-semibold text-ink">判读结果</h2>
        {score ? (
          <>
            <p className="text-elder-2xl font-bold text-ink">
              总分 {score.total} 分 · 等级 {score.level}
            </p>
            {score.interpretation ? (
              <p className="text-elder text-ink">{score.interpretation}</p>
            ) : null}
            {score.explanation ? (
              <p className="text-elder text-ink-soft">{score.explanation}</p>
            ) : null}
            {score.severity ? (
              <p className="text-elder text-ink-soft">严重程度：{score.severity}</p>
            ) : null}
            {score.rule_refs && score.rule_refs.length ? (
              <p className="text-elder text-ink-soft">
                规则依据：{score.rule_refs.join("、")}
              </p>
            ) : null}
          </>
        ) : (
          <p className="text-elder text-ink-soft">本次评估暂未生成判读结论。</p>
        )}

        {result.needs_manual_review ? (
          <p className="rounded-xl border-2 border-amber-300 bg-amber-50 px-4 py-3 text-elder text-amber-900">
            本次评估存在缺项或数据异常，需要工作人员人工复核后才能确认结论。
          </p>
        ) : null}
      </section>

      {shouldShowQuality(quality) && quality ? <QualityCard quality={quality} /> : null}

      {score?.flags && score.flags.length ? (
        <section className="card card-pad">
          <h2 className="text-elder-xl font-semibold text-ink">阳性项</h2>
          <ul className="mt-3 space-y-2">
            {score.flags.map((flag) => (
              <li
                key={flag}
                className="rounded-xl border-2 border-amber-300 bg-amber-50 px-4 py-3 text-elder text-amber-900"
              >
                {flag}
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      {followups.length ? (
        <section className="card card-pad">
          <h2 className="text-elder-xl font-semibold text-ink">建议追加的评估</h2>
          <p className="mt-1 text-elder text-ink-soft">
            筛查发现还有些方面需要进一步了解。加不加做、什么时候做，由你和医生商量决定。
          </p>
          <ul className="mt-3 space-y-3">
            {followups.map((item) => {
              const href = `/elder/scale/${encodeURIComponent(item.target_scale)}`;
              const finishedBefore =
                item.status === "reused" && item.session_status === "finished";
              return (
                <li
                  key={item.branch_code || item.target_scale}
                  className="rounded-xl border border-slate-200 bg-slate-50 px-4 py-3"
                >
                  <p className="text-elder font-semibold text-ink">
                    {item.target_name || item.target_scale}
                  </p>
                  {item.reason ? (
                    <p className="mt-1 text-elder text-ink-soft">{item.reason}</p>
                  ) : null}
                  <p className="mt-1 text-elder text-ink-soft">
                    {followupStatusText(item)}
                  </p>
                  {item.status === "skipped" ? null : (
                    <Link href={href} className="mt-3 block">
                      <BigButton size="lg" fullWidth>
                        {finishedBefore
                          ? "查看结果"
                          : item.status === "reused"
                            ? "继续填写"
                            : "开始评估"}
                      </BigButton>
                    </Link>
                  )}
                </li>
              );
            })}
          </ul>
        </section>
      ) : null}

      <section className="card card-pad">
        <h2 className="text-elder-xl font-semibold text-ink">逐题作答与得分</h2>
        <p className="mt-1 text-elder text-ink-soft">
          结论可回溯到每一道题的作答与分值。
        </p>
        <ul className="mt-4 space-y-3">
          {list.map((question, position) => {
            const detail = scoreForQuestion(question, answers[question.code]);
            return (
              <li
                key={question.code}
                className="rounded-xl border border-slate-200 bg-slate-50 p-4"
              >
                <p className="text-elder font-semibold text-ink">
                  第 {position + 1} 题 · {question.text}
                </p>
                <p className="mt-1 text-elder text-ink-soft">
                  你的作答：{detail.text}
                </p>
                <p className="text-elder text-ink-soft">
                  本题得分：
                  {detail.score === null ? "实测项／不计分" : `${detail.score} 分`}
                </p>
              </li>
            );
          })}
        </ul>
      </section>
    </div>
  );
}

/**
 * 采集质量提示卡。
 *
 * 放在判读结果下方而不是上方：先给结论，再说明「这份问卷答得怎么样」。
 * 措辞一律用「建议核实」「可以告诉工作人员」，不写成警告——老人看到红字会以为
 * 自己得了病，而这一栏说的是问卷，不是病情。
 */
function QualityCard({ quality }: { quality: AssessmentQuality }) {
  const metricsLine = qualityMetricsLine(quality);
  return (
    <section className={`card card-pad border-2 ${qualityCardTone(quality.level)}`}>
      <h2 className="text-elder-xl font-semibold text-ink">这份问卷的填写情况</h2>
      <p className="mt-1 text-elder text-ink-soft">{quality.summary}</p>
      <ul className="mt-3 space-y-3">
        {quality.flags.map((flag) => (
          <li
            key={flag.code}
            className={`rounded-xl border px-4 py-3 text-elder ${flagTone(flag.severity)}`}
          >
            <p className="font-semibold">{flag.title}</p>
            <p className="mt-1">{flag.detail}</p>
            <p className="mt-1 text-ink-soft">{flag.advice}</p>
          </li>
        ))}
      </ul>
      {metricsLine ? <p className="mt-3 text-elder text-ink-soft">{metricsLine}</p> : null}
    </section>
  );
}
