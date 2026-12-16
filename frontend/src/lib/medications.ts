/**
 * 结构化用药列表的前端校验（A-19），与服务端 `_clean_medications` 同一口径：
 * 去首尾空白、保序去重、最多 30 条、单条最长 40 字。
 *
 * 这里只帮用户尽早看到提示；最终以服务端校验为准（服务端超限直接 400 不落库）。
 */

export const MAX_MEDICATIONS = 30;
export const MAX_MEDICATION_LENGTH = 40;

export interface AddMedicationResult {
  items: string[];
  error: string;
}

export function cleanMedicationName(raw: unknown): string {
  return typeof raw === "string" ? raw.trim() : "";
}

export function addMedication(items: string[], raw: string): AddMedicationResult {
  const name = cleanMedicationName(raw);
  if (!name) return { items, error: "请输入药名" };
  if (name.length > MAX_MEDICATION_LENGTH) {
    return { items, error: `单条用药名称不能超过 ${MAX_MEDICATION_LENGTH} 字` };
  }
  if (items.includes(name)) {
    return { items, error: `列表里已经有「${name}」` };
  }
  if (items.length >= MAX_MEDICATIONS) {
    return { items, error: `最多录入 ${MAX_MEDICATIONS} 条用药` };
  }
  return { items: [...items, name], error: "" };
}

export function removeMedication(items: string[], index: number): string[] {
  if (index < 0 || index >= items.length) return items;
  return items.filter((_, position) => position !== index);
}

/** 读接口返回值归一：非数组给空列表，脏项丢弃，去重 */
export function normalizeMedicationList(raw: unknown): string[] {
  if (!Array.isArray(raw)) return [];
  const result: string[] = [];
  raw.forEach((item) => {
    const name = cleanMedicationName(item);
    if (!name || name.length > MAX_MEDICATION_LENGTH) return;
    if (result.includes(name)) return;
    if (result.length >= MAX_MEDICATIONS) return;
    result.push(name);
  });
  return result;
}

export function sameMedicationList(left: string[], right: string[]): boolean {
  return left.length === right.length && left.every((item, index) => item === right[index]);
}
