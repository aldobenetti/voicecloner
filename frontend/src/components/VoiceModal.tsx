import { useEffect, useRef, useState } from "react";
import { api, GEMINI_API_KEY_URL } from "../api";
import { formatDuration, playUrl } from "../audio";
import type { Voice } from "../types";
import { Modal } from "./Modal";

type T = (key: string, vars?: Record<string, string | number>) => string;

interface Props {
  voice: Voice;
  geminiReady: boolean;
  t: T;
  onClose: () => void;
  onChange: (voice: Voice) => void;
  onDeleted: () => void;
  onError: (message: string) => void;
}

export function VoiceModal({ voice, geminiReady, t, onClose, onChange, onDeleted, onError }: Props) {
  const [name, setName] = useState(voice.name);
  const [refText, setRefText] = useState(voice.ref_text);
  const [busy, setBusy] = useState<string | null>(null);
  const [dirtyMaster, setDirtyMaster] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    setName(voice.name);
    setRefText(voice.ref_text);
  }, [voice.id, voice.name, voice.ref_text]);

  const guard = async (label: string, action: () => Promise<void>) => {
    if (busy) return;
    setBusy(label);
    try {
      await action();
    } catch (error) {
      onError((error as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const patch = (body: Parameters<typeof api.updateVoice>[1], label: string) =>
    guard(label, async () => onChange(await api.updateVoice(voice.id, body)));

  const segments = voice.segments;

  const move = (index: number, direction: -1 | 1) =>
    guard("reorder", async () => {
      const ids = segments.map((segment) => segment.id);
      const target = index + direction;
      if (target < 0 || target >= ids.length) return;
      [ids[index], ids[target]] = [ids[target], ids[index]];
      await api.reorderSegments(voice.id, ids);
      onChange(await api.buildMaster(voice.id));
    });

  const masterDuration = voice.master_duration ?? 0;

  return (
    <Modal
      title={`${t("voice.title")} — ${voice.name}`}
      onClose={onClose}
      wide
      footer={
        <>
          <button
            className="btn danger"
            onClick={() => {
              if (window.confirm(t("voice.confirmDelete", { name: voice.name }))) {
                void guard("delete", async () => {
                  await api.deleteVoice(voice.id);
                  onDeleted();
                });
              }
            }}
          >
            {t("common.delete")}
          </button>
          <span className="spacer" />
          <button className="btn" onClick={onClose}>
            {t("common.close")}
          </button>
        </>
      }
    >
      <div className="voice-grid">
        <label className="field">
          <span>{t("voice.name")}</span>
          <input
            value={name}
            onChange={(event) => setName(event.target.value)}
            onBlur={() => {
              if (name.trim() && name.trim() !== voice.name) void patch({ name: name.trim() }, "name");
            }}
          />
        </label>

        <label className="field checkbox">
          <input
            type="checkbox"
            checked={Boolean(voice.normalize)}
            onChange={(event) => void patch({ normalize: event.target.checked }, "normalize")}
          />
          <span>{t("voice.normalize")}</span>
        </label>
      </div>

      <div className="field">
        <div className="field-head">
          <span>{t("voice.refText")}</span>
          <button
            className="btn small"
            disabled={Boolean(busy) || (geminiReady && !voice.has_master)}
            title={geminiReady ? undefined : t("gemini.notConfigured")}
            onClick={() => {
              if (!geminiReady) {
                window.open(GEMINI_API_KEY_URL, "_blank", "noopener,noreferrer");
                return;
              }
              void guard("transcribe", async () => onChange(await api.transcribeVoice(voice.id)));
            }}
          >
            {busy === "transcribe" ? t("voice.transcribing") : t("voice.transcribe")}
          </button>
        </div>
        <textarea
          rows={3}
          value={refText}
          onChange={(event) => setRefText(event.target.value)}
          onBlur={() => {
            if (refText.trim() !== voice.ref_text) void patch({ ref_text: refText.trim() }, "ref");
          }}
        />
        <small className="hint">{t("voice.refTextHint")}</small>
      </div>

      <div className="field">
        <div className="field-head">
          <span>{t("voice.segments")}</span>
          <div className="row">
            <input
              ref={fileInput}
              type="file"
              accept="audio/*"
              multiple
              hidden
              onChange={(event) => {
                const files = event.target.files;
                if (!files || files.length === 0) return;
                void guard("upload", async () => {
                  const result = await api.uploadSegments(voice.id, files);
                  onChange(result.voice);
                  setDirtyMaster(true);
                });
                event.target.value = "";
              }}
            />
            <button className="btn small" disabled={Boolean(busy)} onClick={() => fileInput.current?.click()}>
              {busy === "upload" ? t("common.loading") : t("voice.upload")}
            </button>
          </div>
        </div>

        {segments.length === 0 ? (
          <p className="hint">{t("voice.segmentsEmpty")}</p>
        ) : (
          <ul className="segments">
            {segments.map((segment, index) => (
              <li key={segment.id} className={segment.enabled ? "segment" : "segment disabled"}>
                <input
                  type="checkbox"
                  checked={Boolean(segment.enabled)}
                  title={t("voice.enable")}
                  onChange={(event) =>
                    guard("toggle", async () => {
                      await api.toggleSegment(voice.id, segment.id, event.target.checked);
                      onChange(await api.buildMaster(voice.id));
                    })
                  }
                />
                <span className="segment-name" title={segment.original_name ?? segment.id}>
                  {segment.original_name ?? segment.id}
                </span>
                <span className="segment-duration">{formatDuration(segment.duration)}</span>
                <button
                  className="icon-btn"
                  title={t("line.play")}
                  onClick={() => playUrl(`/api/voices/${voice.id}/segments/${segment.id}/audio`)}
                >
                  ▶
                </button>
                <button className="icon-btn" title={t("voice.moveUp")} onClick={() => move(index, -1)}>
                  ↑
                </button>
                <button className="icon-btn" title={t("voice.moveDown")} onClick={() => move(index, 1)}>
                  ↓
                </button>
                <button
                  className="icon-btn danger"
                  title={t("voice.remove")}
                  onClick={() =>
                    guard("remove-segment", async () => {
                      await api.deleteSegment(voice.id, segment.id);
                      onChange(await api.buildMaster(voice.id));
                    })
                  }
                >
                  ✕
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="master-box">
        <div>
          <strong>{t("voice.master")}</strong>
          <span className="muted">
            {" "}
            · {formatDuration(masterDuration)} · {voice.ready ? t("voice.ready") : t("voice.notReady")}
          </span>
          <p className="hint">{t("voice.masterHint")}</p>
          {dirtyMaster ? <p className="warn">{t("voice.masterHint")}</p> : null}
          {masterDuration > 0 && masterDuration < 3 ? <p className="warn">{t("voice.tooShort")}</p> : null}
          {masterDuration > 10 ? <p className="warn">{t("voice.tooLong")}</p> : null}
          {masterDuration > 20 ? <p className="warn">{t("voice.veryLong")}</p> : null}
        </div>
        <div className="row">
          <button
            className="btn small"
            disabled={Boolean(busy)}
            onClick={() =>
              guard("master", async () => {
                onChange(await api.buildMaster(voice.id));
                setDirtyMaster(false);
              })
            }
          >
            {voice.has_master ? t("voice.rebuildMaster") : t("voice.buildMaster")}
          </button>
          <button
            className="icon-btn"
            disabled={!voice.has_master}
            title={t("line.play")}
            onClick={() => playUrl(`/api/voices/${voice.id}/master/audio`)}
          >
            ▶
          </button>
        </div>
      </div>
    </Modal>
  );
}
