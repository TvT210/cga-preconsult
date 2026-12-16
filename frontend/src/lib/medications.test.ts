import { describe, expect, it } from "vitest";

import {
  MAX_MEDICATIONS,
  MAX_MEDICATION_LENGTH,
  addMedication,
  normalizeMedicationList,
  removeMedication,
  sameMedicationList,
} from "./medications";

describe("结构化用药列表（A-19）", () => {
  it("添加时去首尾空白并拒绝空项", () => {
    expect(addMedication([], "  氨氯地平  ")).toEqual({ items: ["氨氯地平"], error: "" });
    expect(addMedication([], "   ").error).toBe("请输入药名");
  });

  it("重复药名不再加入", () => {
    const result = addMedication(["氨氯地平"], "氨氯地平");
    expect(result.items).toEqual(["氨氯地平"]);
    expect(result.error).toContain("已经有");
  });

  it("单条超长与总数超限都给出明确提示", () => {
    expect(addMedication([], "a".repeat(MAX_MEDICATION_LENGTH + 1)).error).toContain("不能超过");
    const full = Array.from({ length: MAX_MEDICATIONS }, (_, index) => `药${index}`);
    expect(addMedication(full, "新药").error).toContain("最多录入");
  });

  it("删除只影响指定下标，越界无副作用", () => {
    expect(removeMedication(["a", "b", "c"], 1)).toEqual(["a", "c"]);
    const list = ["a"];
    expect(removeMedication(list, 5)).toBe(list);
  });

  it("接口返回的脏列表会归一", () => {
    expect(normalizeMedicationList([" 氨氯地平 ", "", 42, "氨氯地平", "二甲双胍"])).toEqual([
      "氨氯地平",
      "二甲双胍",
    ]);
    expect(normalizeMedicationList(null)).toEqual([]);
  });

  it("比较是否未改动", () => {
    expect(sameMedicationList(["a", "b"], ["a", "b"])).toBe(true);
    expect(sameMedicationList(["a"], ["a", "b"])).toBe(false);
  });
});
