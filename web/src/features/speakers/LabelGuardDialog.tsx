// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import { useEffect, useRef } from "react";
import type { LabelGuardWarning } from "../../api/types";
import { Portal } from "../../components/ui/Portal";

/**
 * Explicit confirmation modal shown when a manual speaker label or new-person creation
 * conflicts with the enrolled voiceprint library or spans multiple distinct speakers.
 */
export function LabelGuardDialog({
  warning,
  chosenLabel,
  busy = false,
  onUseRecommended,
  onConfirmOriginal,
  onCancel,
}: {
  warning: LabelGuardWarning | null;
  chosenLabel: string;
  busy?: boolean;
  onUseRecommended?: (personId: string, displayName: string) => void;
  onConfirmOriginal: () => void;
  onCancel: () => void;
}) {
  const ref = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!warning) return;
    const prev = document.activeElement as HTMLElement | null;
    ref.current?.focus({ preventScroll: true });
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !busy) {
        e.preventDefault();
        e.stopPropagation();
        onCancel();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => {
      window.removeEventListener("keydown", onKey, true);
      if (prev?.isConnected) prev.focus();
    };
  }, [warning, busy, onCancel]);

  if (!warning) return null;

  const recId = warning.recommended_person_id ?? null;
  const recName = warning.recommended_display_name ?? null;

  return (
    <Portal>
      <div
        className="dialog-overlay"
        onMouseDown={() => {
          if (!busy) onCancel();
        }}
      >
        <div
          ref={ref}
          className="label-guard-dialog"
          role="dialog"
          aria-modal="true"
          aria-label="声纹核查提醒"
          tabIndex={-1}
          onMouseDown={(e) => e.stopPropagation()}
        >
          <div className="label-guard-head">
            <span className="label-guard-badge" aria-hidden>
              声纹核查
            </span>
            <strong>{warning.title}</strong>
          </div>
          <p className="label-guard-message">{warning.message}</p>
          <div className="label-guard-actions">
            {recId && recName && onUseRecommended ? (
              <button
                type="button"
                className="primary"
                disabled={busy}
                onClick={() => onUseRecommended(recId, recName)}
              >
                改标为「{recName}」
              </button>
            ) : null}
            <button
              type="button"
              className={recId ? "ghost" : "primary"}
              disabled={busy}
              onClick={onConfirmOriginal}
            >
              {warning.type === "mixed_selection" ? `仍全部标为「${chosenLabel}」` : `仍标为「${chosenLabel}」`}
            </button>
            <button type="button" className="ghost" disabled={busy} onClick={onCancel}>
              取消返回
            </button>
          </div>
        </div>
      </div>
    </Portal>
  );
}
