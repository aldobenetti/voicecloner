import { useEffect, useRef, useState } from "react";
import type { Line, Project } from "../types";
import { formatDuration } from "../audio";

type T = (key: string, vars?: Record<string, string | number>) => string;

interface Props {
  project: Project;
  t: T;
  currentLineId: string | null;
  playingId: string | null;
  busy: boolean;
  onPlay: (id: string) => void;
  onEdit: (id: string, text: string) => void;
  onDelete: (id: string) => void;
  onRegenerate: (id: string) => void;
  onAdd: () => void;
}

function LineRow({
  line,
  t,
  running,
  playing,
  busy,
  onPlay,
  onEdit,
  onDelete,
  onRegenerate,
}: {
  line: Line;
  t: T;
  running: boolean;
  playing: boolean;
  busy: boolean;
  onPlay: (id: string) => void;
  onEdit: (id: string, text: string) => void;
  onDelete: (id: string) => void;
  onRegenerate: (id: string) => void;
}) {
  const [value, setValue] = useState(line.text);
  const ref = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    setValue(line.text);
  }, [line.text]);

  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    element.style.height = "auto";
    element.style.height = `${element.scrollHeight}px`;
  }, [value]);

  const commit = () => {
    const next = value.trim();
    if (next !== line.text.trim()) onEdit(line.id, next);
  };

  const statusClass = running ? "running" : line.valid ? "valid" : line.status === "error" ? "error" : "idle";
  const statusLabel = running
    ? t("line.running")
    : line.valid
      ? t("line.valid")
      : line.status === "error"
        ? t("line.error")
        : t("line.missing");

  return (
    <div className={`line ${statusClass} ${running ? "is-running" : ""} ${playing ? "is-playing" : ""}`}>
      <div className="line-num">{line.seq + 1}</div>
      <textarea
        ref={ref}
        rows={1}
        wrap="off"
        spellCheck={false}
        value={value}
        placeholder={t("line.empty")}
        onChange={(event) => setValue(event.target.value)}
        onBlur={commit}
        onKeyDown={(event) => {
          if (event.key === "Enter" && !event.shiftKey) {
            event.preventDefault();
            commit();
            (event.target as HTMLTextAreaElement).blur();
          }
          if (event.key === "Escape") {
            setValue(line.text);
            (event.target as HTMLTextAreaElement).blur();
          }
        }}
      />
      <div className="line-status" title={line.error ?? statusLabel}>
        {running ? <span className="spinner" /> : line.valid ? "✓" : line.status === "error" ? "✗" : "•"}
        <span className="line-duration">
          {formatDuration(line.duration)}
          {line.infer_seconds != null || line.prompt_seconds != null ? (
            <span className="line-times">
              {" "}
              (prompt {line.prompt_seconds?.toFixed(2) ?? "—"}s{line.prompt_cache_hit ? " cached" : ""}
              {" / "}inf {line.infer_seconds?.toFixed(2) ?? "—"}s
              {line.decode_seconds != null ? ` / dec ${line.decode_seconds.toFixed(2)}s` : ""}
              {line.gen_seconds != null ? ` / tot ${line.gen_seconds.toFixed(2)}s` : ""})
            </span>
          ) : null}
        </span>
      </div>
      <div className="line-actions">
        {line.valid ? (
          <button
            className={`icon-btn ${playing ? "active" : ""}`}
            title={t("line.play")}
            onClick={() => onPlay(line.id)}
          >
            {playing ? "⏵" : "▶"}
          </button>
        ) : (
          <button className="icon-btn" disabled title={t("line.play")}>
            ▶
          </button>
        )}
        <button
          className="icon-btn"
          title={t("line.regenerate")}
          disabled={busy || !line.text.trim()}
          onClick={() => onRegenerate(line.id)}
        >
          ⟳
        </button>
        <button className="icon-btn danger" title={t("line.delete")} onClick={() => onDelete(line.id)}>
          ✕
        </button>
      </div>
      {line.error ? <div className="line-error">{line.error}</div> : null}
    </div>
  );
}

export function LineList({ project, t, currentLineId, playingId, busy, onPlay, onEdit, onDelete, onRegenerate, onAdd }: Props) {
  const listRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!currentLineId) return;
    const element = listRef.current?.querySelector(`[data-line="${currentLineId}"]`);
    element?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [currentLineId]);

  return (
    <div className="lines" ref={listRef}>
      {project.lines.length === 0 ? (
        <div className="empty-lines">
          <p>{t("paste.hint")}</p>
          <button className="btn" onClick={onAdd}>
            {t("toolbar.addLine")}
          </button>
        </div>
      ) : null}

      {project.lines.map((line) => (
        <div key={line.id} data-line={line.id}>
          <LineRow
            line={line}
            t={t}
            running={currentLineId === line.id && line.status !== "valid"}
            playing={playingId === line.id}
            busy={busy}
            onPlay={onPlay}
            onEdit={onEdit}
            onDelete={onDelete}
            onRegenerate={onRegenerate}
          />
        </div>
      ))}

      {project.lines.length > 0 ? (
        <button className="add-line" onClick={onAdd} disabled={busy}>
          + {t("toolbar.addLine")}
        </button>
      ) : null}
    </div>
  );
}
