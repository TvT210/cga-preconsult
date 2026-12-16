"use client";

import { useCallback, useEffect, useState } from "react";

import { api } from "@/lib/api";
import {
  MAX_MEDICATIONS,
  addMedication,
  normalizeMedicationList,
  removeMedication,
  sameMedicationList,
} from "@/lib/medications";
import { useToast } from "@/components/Toast";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ClinError, ClinLoading, ClinSection } from "@/app/staff/_components/clinical";

interface MedicationsPayload {
  patient_id?: number;
  medications?: string[];
  source?: string;
  updated_at?: string;
}

/**
 * 医护端「结构化用药画像」编辑区（A-19）。
 *
 * 与预问诊原文分开：上方「当前用药」是家属自己说的一段话，只作原文存档；
 * 这里维护的是 `patient_medical_profiles.medications`，A-8 的用药冲突检测与匹配都读它。
 * 保存时整表替换，列表没变就不发请求（服务端也不写审计）。
 */
export function MedicationProfileEditor({ patientId }: { patientId: string }) {
  const toast = useToast();
  const [saved, setSaved] = useState<string[]>([]);
  const [items, setItems] = useState<string[]>([]);
  const [draft, setDraft] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    if (!patientId) {
      setLoading(false);
      return;
    }
    setLoading(true);
    setError("");
    try {
      const payload = await api.get<MedicationsPayload>(`/patients/${patientId}/medications`, undefined, {
        silent: true,
      });
      const list = normalizeMedicationList(payload?.medications);
      setSaved(list);
      setItems(list);
    } catch (err) {
      setError(err instanceof Error ? err.message : "暂时无法读取用药画像。");
    } finally {
      setLoading(false);
    }
  }, [patientId]);

  useEffect(() => {
    void load();
  }, [load]);

  const dirty = !sameMedicationList(saved, items);

  const handleAdd = () => {
    const result = addMedication(items, draft);
    if (result.error) {
      toast(result.error, "warning");
      return;
    }
    setItems(result.items);
    setDraft("");
  };

  const handleRemove = (index: number) => {
    setItems((prev) => removeMedication(prev, index));
  };

  const handleSave = async () => {
    if (!dirty || saving) return;
    setSaving(true);
    try {
      const payload = await api.put<MedicationsPayload>(`/patients/${patientId}/medications`, {
        medications: items,
      });
      const list = normalizeMedicationList(payload?.medications);
      setSaved(list);
      setItems(list);
      toast(list.length ? "当前用药已保存，冲突检测将按新列表核对。" : "已清空当前用药列表。", "success");
    } catch {
      /* 错误提示已由 api 层统一处理 */
    } finally {
      setSaving(false);
    }
  };

  if (loading) {
    return (
      <ClinSection title="当前用药（结构化画像）">
        <ClinLoading label="正在读取用药画像…" />
      </ClinSection>
    );
  }

  if (error) {
    return (
      <ClinSection title="当前用药（结构化画像）">
        <ClinError message={error} onRetry={() => void load()} />
      </ClinSection>
    );
  }

  return (
    <ClinSection
      title="当前用药（结构化画像）"
      extra={
        <span className="text-clin-xs text-clin-fg-muted">
          已录入 {items.length} / {MAX_MEDICATIONS} 条
        </span>
      }
    >
      <p className="mb-3 text-clin-xs leading-relaxed text-clin-fg-muted">
        上方「当前用药」是预问诊原文，只作存档；这里维护的结构化列表供 A-8
        用药冲突检测与疾病匹配读取。改完点保存才生效。
      </p>

      {items.length ? (
        <ul className="mb-3 flex flex-wrap gap-2">
          {items.map((name, index) => (
            <li
              key={name}
              className="inline-flex items-center gap-1.5 rounded-clin border border-clin-border bg-clin-muted px-2.5 py-1 text-clin-sm text-clin-fg"
            >
              <span>{name}</span>
              <button
                type="button"
                aria-label={`移除 ${name}`}
                title={`移除 ${name}`}
                onClick={() => handleRemove(index)}
                className="text-clin-fg-subtle transition-colors hover:text-clin-danger"
              >
                ×
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="mb-3 text-clin-sm text-clin-fg-subtle">
          暂未录入结构化用药。老人或家属在预问诊里说过的药可以核对后补到这里。
        </p>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <Input
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") {
              event.preventDefault();
              handleAdd();
            }
          }}
          placeholder="例如：氨氯地平"
          aria-label="添加用药"
          className="max-w-[260px]"
        />
        <Button type="button" variant="outline" size="sm" onClick={handleAdd}>
          添加
        </Button>
        <Button
          type="button"
          size="sm"
          onClick={() => void handleSave()}
          disabled={!dirty || saving}
        >
          {saving ? "保存中…" : "保存用药"}
        </Button>
        {!dirty ? (
          <span className="text-clin-xs text-clin-fg-subtle">当前列表与已保存一致</span>
        ) : (
          <span className="text-clin-xs text-clin-fg-muted">有修改尚未保存</span>
        )}
      </div>
    </ClinSection>
  );
}
