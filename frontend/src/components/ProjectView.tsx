import { useEffect, useRef, useState } from "react";
import { api, GEMINI_API_KEY_URL } from "../api";
import type { ExportResult, Project, Status, TokenizerTest, Voice } from "../types";
import { LineList } from "./LineList";
import { Modal } from "./Modal";
import { formatDuration } from "../audio";

type T = (key: string, vars?: Record<string, string | number>) => string;

type PlayMode = "idle" | "playing";

interface Props {
  project: Project;
  voices: Voice[];
  status: Status | null;
  t: T;
  onProject: (project: Project) => void;
  onDeleted: () => void;
  onToast: (message: string) => void;
  onError: (message: string) => void;
}

const LANGUAGES = [
  { value: "it", label: "Italiano" },
  { value: "en", label: "English" },
  { value: "es", label: "Español" },
  { value: "fr", label: "Français" },
  { value: "de", label: "Deutsch" },
  { value: "pt", label: "Português" },
  { value: "", label: "Auto" },
];

export function ProjectView({ project, voices, status, t, onProject, onDeleted, onToast, onError }: Props) {
  const [busy, setBusy] = useState<string | null>(null);
  const [name, setName] = useState(project.name);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [pasteOpen, setPasteOpen] = useState(false);
  const [pasteText, setPasteText] = useState("");
  const [clearOpen, setClearOpen] = useState(false);
  const [normalizeOpen, setNormalizeOpen] = useState(false);
  const [exportResult, setExportResult] = useState<ExportResult | null>(null);
  const [tokenizerTest, setTokenizerTest] = useState<TokenizerTest | null>(null);
  const [tokenizerStamp, setTokenizerStamp] = useState(0);
  const [tokenizerBusy, setTokenizerBusy] = useState(false);
  const [geminiKeyInput, setGeminiKeyInput] = useState("");
  const [geminiReady, setGeminiReady] = useState(false);
  // Volume in un ref (non state): startUrl lo legge senza closure stantie e
  // cambiarlo non re-renderizza la vista. Tempo/pausa vivono in NowPlaying.
  const volumeRef = useRef(1);

  // Riproduzione in coda: parte dalla riga scelta e prosegue con le successive,
  // aspettando quelle che la generazione non ha ancora prodotto.
  const [playMode, setPlayMode] = useState<PlayMode>("idle");
  const [playId, setPlayId] = useState<string | null>(null);
  const [waitingId, setWaitingId] = useState<string | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const linesRef = useRef(project.lines);
  const modeRef = useRef<PlayMode>("idle");
  const targetRef = useRef<string | null>(null);
  linesRef.current = project.lines;
  modeRef.current = playMode;

  const stopAudio = () => {
    const audio = audioRef.current;
    if (audio) {
      audio.pause();
      audio.src = "";
      audio.currentTime = 0;
    }
    setPlayMode("idle");
    setPlayId(null);
    setWaitingId(null);
    targetRef.current = null;
  };

  useEffect(
    () => () => {
      audioRef.current?.pause();
      audioRef.current = null;
    },
    [],
  );

  // Stato chiave Gemini dallo status globale (polling in App); il salvataggio
  // locale aggiorna subito questo stato senza attendere il prossimo poll.
  useEffect(() => {
    if (status) setGeminiReady(status.gemini_ready);
  }, [status?.gemini_ready]);

  const running = project.job?.state === "queued" || project.job?.state === "running";
  const currentLineId = running ? project.job?.current_line_id ?? null : null;
  const activeVoice = voices.find((voice) => voice.id === project.voice_id) ?? null;
  const engineBusy = status?.engine.loaded === false && Boolean(busy);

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

  const patchProject = (body: Parameters<typeof api.updateProject>[1]) =>
    guard("patch", async () => onProject(await api.updateProject(project.id, body)));

  // ---------------------------------------------------------------- motore (globale)
  const runTokenizerTest = async () => {
    setTokenizerBusy(true);
    try {
      const result = await api.testTokenizer(project.voice_id);
      setTokenizerTest(result);
      setTokenizerStamp(Date.now());
    } catch (error) {
      onError((error as Error).message);
    } finally {
      setTokenizerBusy(false);
    }
  };

  // ---------------------------------------------------------------- riproduzione
  const advance = () => {
    const lines = linesRef.current;
    const index = lines.findIndex((line) => line.id === targetRef.current);
    const next = index >= 0 ? lines[index + 1] : undefined;
    if (modeRef.current !== "playing" || !next) {
      setPlayMode("idle");
      setPlayId(null);
      setWaitingId(null);
      targetRef.current = null;
      return;
    }
    targetRef.current = next.id;
    if (next.valid) {
      startUrl(next.id);
    } else {
      setPlayId(null);
      setWaitingId(next.id);
    }
  };

  const startUrl = (id: string) => {
    let audio = audioRef.current;
    if (!audio) {
      audio = new Audio();
      audioRef.current = audio;
    }
    audio.onended = () => advance();
    audio.onerror = () => {
      // file non ancora generato (o sparito): resta in attesa
      setPlayId(null);
      setWaitingId(id);
    };
    audio.src = `/api/lines/${id}/audio?t=${Date.now()}`;
    audio.volume = volumeRef.current;
    setPlayId(id);
    setWaitingId(null);
    void audio.play().catch(() => {
      /* autoplay bloccato dal browser: l'utente riprova */
    });
  };

  const playFrom = (id: string) => {
    targetRef.current = id;
    setPlayMode("playing");
    const line = linesRef.current.find((item) => item.id === id);
    if (!line) return;
    if (line.valid) {
      startUrl(id);
    } else {
      setPlayId(null);
      setWaitingId(id);
    }
  };

  const togglePlay = () => {
    if (playMode === "idle") {
      const first = project.lines.find((line) => line.valid && line.text.trim());
      if (first) {
        playFrom(first.id);
        return;
      }
      const pending = project.lines.find((line) => line.text.trim());
      if (pending && running) {
        // generazione in corso: aspetta la prima riga pronta
        targetRef.current = pending.id;
        setPlayMode("playing");
        setPlayId(null);
        setWaitingId(pending.id);
        return;
      }
      onToast(t("play.nothing"));
      return;
    }
    if (playMode === "playing") {
      // fermo subito l'audio in corso
      stopAudio();
      return;
    }
    // idle → avvio la coda
  };

  useEffect(() => {
    if (!waitingId) return;
    if (playMode !== "playing") {
      setWaitingId(null);
      return;
    }
    const line = project.lines.find((item) => item.id === waitingId);
    if (line?.valid) startUrl(waitingId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project, waitingId, playMode]);

  const waitingLine = waitingId ? project.lines.find((line) => line.id === waitingId) : null;
  const currentLine = playId ? project.lines.find((line) => line.id === playId) : null;

  const copyAll = () =>
    guard("copy", async () => {
      const text = project.lines.map((line) => line.text).join("\n");
      try {
        await navigator.clipboard.writeText(text);
        onToast(`${project.lines.length} → clipboard`);
      } catch {
        onError(t("warn.clipboard"));
      }
    });

  const pasteFromClipboard = () =>
    guard("paste", async () => {
      try {
        const text = await navigator.clipboard.readText();
        if (text.trim()) {
          onProject(await api.setLines(project.id, text));
          return;
        }
      } catch {
        /* fallback sulla finestra */
      }
      setPasteText("");
      setPasteOpen(true);
    });

  const doExport = () =>
    guard("export", async () => {
      const result = await api.exportProject(project.id);
      setExportResult(result);
      onToast(t("common.exported", { name: result.name }));
    });

  return (
    <>
      <section className="workspace">
      <header className="topbar">
        <div className="topbar-main">
          <input
            className="project-name"
            value={name}
            onChange={(event) => setName(event.target.value)}
            onBlur={() => {
              if (name.trim() && name.trim() !== project.name) void patchProject({ name: name.trim() });
            }}
          />
          <div className="badges">
            <span className="badge">{t("toolbar.validOf", { valid: project.valid_count, total: project.total_count })}</span>
            {activeVoice ? (
              <span className={`badge ${activeVoice.ready ? "ok" : "warn"}`}>
                {activeVoice.name} · {activeVoice.ready ? t("voice.ready") : t("voice.notReady")}
              </span>
            ) : (
              <span className="badge warn">{t("project.noVoice")}</span>
            )}
          </div>
        </div>
        <div className="topbar-actions">
          <button className="btn" onClick={() => setSettingsOpen((value) => !value)}>
            {t("project.settings")}
          </button>
          <button
            className="btn danger"
            onClick={() => {
              if (window.confirm(t("nav.deleteProject"))) {
                void guard("delete-project", async () => {
                  await api.deleteProject(project.id);
                  onDeleted();
                });
              }
            }}
          >
            {t("common.delete")}
          </button>
        </div>
      </header>

      {settingsOpen ? (
        <div className="settings">
          <label className="field inline">
            <span>{t("project.language")}</span>
            <select value={project.language} onChange={(event) => void patchProject({ language: event.target.value })}>
              {LANGUAGES.map((language) => (
                <option key={language.value} value={language.value}>
                  {language.label}
                </option>
              ))}
            </select>
          </label>
          <label className="field inline">
            <span>{t("project.steps")}</span>
            <input
              key={`steps-${project.num_step}`}
              type="number"
              min={4}
              max={64}
              step={4}
              defaultValue={project.num_step}
              onBlur={(event) => {
                const value = Number(event.target.value);
                if (value && value !== project.num_step) void patchProject({ num_step: value });
              }}
            />
          </label>
          <label className="field inline">
            <span>{t("project.speed")}</span>
            <input
              key={`speed-${project.speed}`}
              type="number"
              min={0.5}
              max={2}
              step={0.05}
              defaultValue={project.speed}
              onBlur={(event) => {
                const value = Number(event.target.value);
                if (value && value !== project.speed) void patchProject({ speed: value });
              }}
            />
          </label>
          <label className="field inline">
            <span>{t("project.gap")}</span>
            <input
              key={`gap-${project.gap_ms}`}
              type="number"
              min={0}
              max={3000}
              step={50}
              defaultValue={project.gap_ms}
              onBlur={(event) => {
                const value = Number(event.target.value);
                if (value !== project.gap_ms) void patchProject({ gap_ms: value });
              }}
            />
          </label>
          <div className="settings-foot">
            <div className="settings-head">{t("engine.global")}</div>
            <label className="field inline">
              <span>{t("gemini.apiKey")}</span>
              <input
                type="password"
                autoComplete="off"
                value={geminiKeyInput}
                placeholder={geminiReady ? t("gemini.savedPlaceholder") : t("gemini.keyPlaceholder")}
                onChange={(event) => setGeminiKeyInput(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter") event.currentTarget.blur();
                }}
              />
            </label>
            <button
              className="btn small"
              disabled={!geminiKeyInput.trim() || Boolean(busy)}
              onClick={() =>
                guard("gemini-key", async () => {
                  const result = await api.setGeminiKey(geminiKeyInput.trim());
                  setGeminiReady(result.gemini_ready);
                  setGeminiKeyInput("");
                  onToast(t("gemini.keySaved"));
                })
              }
            >
              {t("gemini.saveKey")}
            </button>
            <span className="hint">{t("gemini.keyHint")}</span>
            <label className="field inline">
              <span>{t("engine.promptCacheSize")}</span>
              <input
                key={`prompt-cache-${status?.prompt_cache_size ?? 8}`}
                type="number"
                min={1}
                max={32}
                step={1}
                defaultValue={status?.prompt_cache_size ?? 8}
                onBlur={(event) => {
                  const value = Math.round(Number(event.target.value));
                  if (Number.isFinite(value) && value !== status?.prompt_cache_size) {
                    void guard("prompt-cache", async () => {
                      await api.setPromptCacheSize(value);
                    });
                  }
                }}
              />
            </label>
            <span className="hint">{t("engine.promptCacheHint")}</span>
            <button
              className="btn small"
              disabled={tokenizerBusy || !status?.engine.loaded}
              onClick={() => void runTokenizerTest()}
            >
              {tokenizerBusy ? t("common.loading") : t("engine.testTokenizer")}
            </button>
            <span className="hint">{t("engine.tokenizerHint")}</span>
            <button
              className="btn small"
              disabled={Boolean(busy)}
              onClick={() =>
                guard("gc", async () => {
                  const report = await api.runGc();
                  onToast(
                    t("engine.gcDone", {
                      files: report.deleted_files,
                      mb: (report.freed_bytes / 1e6).toFixed(1),
                    }),
                  );
                })
              }
            >
              {t("engine.gc")}
            </button>
            {tokenizerTest ? (
              <div className="tokenizer-result">
                <span>
                  tokenizer <b>{tokenizerTest.tokenizer_dtype}</b> ·{" "}
                  {t("engine.testResult", {
                    corr: tokenizerTest.correlation,
                    rms: tokenizerTest.rms,
                    sec: tokenizerTest.seconds,
                    nan: tokenizerTest.nan_samples,
                  })}
                </span>
                <audio
                  controls
                  preload="auto"
                  src={`/api/engine/tokenizer/test.wav?t=${tokenizerStamp}`}
                />
              </div>
            ) : null}
          </div>
        </div>
      ) : null}

      <div className="toolbar">
        <button
          className="btn primary"
          disabled={Boolean(busy) || running || project.total_count === 0 || !activeVoice?.ready}
          onClick={() => guard("generate", async () => onProject(await api.generate(project.id, "missing")))}
        >
          {busy === "generate" ? t("common.loading") : t("toolbar.generateMissing")}
        </button>
        <button
          className="btn"
          disabled={Boolean(busy) || running || project.total_count === 0 || !activeVoice?.ready}
          onClick={() => {
            if (window.confirm(t("confirm.regenerateAllBody"))) {
              void guard("generate-all", async () => onProject(await api.generate(project.id, "all")));
            }
          }}
        >
          {t("toolbar.generateAll")}
        </button>
        <button
          className="btn"
          disabled={!running}
          onClick={() => guard("stop", async () => onProject(await api.stop(project.id)))}
        >
          {t("toolbar.stop")}
        </button>
        <span className="divider" />
        <button
          className={`btn ${playMode !== "idle" ? "primary" : ""}`}
          disabled={project.total_count === 0}
          title={t("play.follows")}
          onClick={togglePlay}
        >
          {playMode === "idle" ? t("play.listen") : t("play.stop")}
        </button>
        <span className="divider" />
        <button
          className="btn"
          disabled={Boolean(busy) || project.total_count === 0}
          title={geminiReady ? undefined : t("gemini.notConfigured")}
          onClick={() => {
            if (!geminiReady) {
              window.open(GEMINI_API_KEY_URL, "_blank", "noopener,noreferrer");
              return;
            }
            setNormalizeOpen(true);
          }}
        >
          {busy === "normalize" ? t("common.loading") : t("toolbar.normalize")}
        </button>
        <span className="divider" />
        <button className="btn" disabled={project.total_count === 0} onClick={() => void copyAll()}>
          {t("toolbar.copy")}
        </button>
        <button className="btn" disabled={Boolean(busy)} onClick={() => void pasteFromClipboard()}>
          {t("toolbar.paste")}
        </button>
        <button className="btn danger" disabled={Boolean(busy)} onClick={() => setClearOpen(true)}>
          {t("toolbar.clear")}
        </button>
        <span className="spacer" />
        <button className="btn accent" disabled={Boolean(busy) || project.valid_count === 0} onClick={() => void doExport()}>
          {busy === "export" ? t("toolbar.exporting") : t("toolbar.export")}
        </button>
      </div>

      <div className="voice-bar">
        <label className="field inline">
          <span>{t("project.voice")}</span>
          <select
            value={project.voice_id ?? ""}
            onChange={(event) => void patchProject({ voice_id: event.target.value || null })}
          >
            <option value="">{t("project.noVoice")}</option>
            {voices.map((voice) => (
              <option key={voice.id} value={voice.id}>
                {voice.name}
              </option>
            ))}
          </select>
        </label>
      </div>

      {running && project.job ? (
        <div className="progress">
          <div className="progress-bar">
            <div
              className="progress-fill"
              style={{ width: `${project.job.total ? (project.job.done / project.job.total) * 100 : 0}%` }}
            />
          </div>
          <span>
            {t("project.progress", { done: project.job.done, total: project.job.total })}
            {engineBusy ? ` · ${t("warn.noModel")}` : ""}
          </span>
        </div>
      ) : null}

      {waitingLine ? (
        <div className="banner">
          {t("play.waiting", { n: waitingLine.seq + 1 })}
        </div>
      ) : null}
      {project.last_job && project.last_job.state === "error" ? (
        <div className="banner error">{project.last_job.message}</div>
      ) : null}
      {activeVoice && !activeVoice.ready ? <div className="banner warn">{t("warn.voiceNotReady")}</div> : null}
      {exportResult ? (
        <div className="banner ok">
          {t("common.exported", { name: exportResult.name })}{" "}
          <a href={`/api/projects/${project.id}/export/latest`} download>
            MP3
          </a>
        </div>
      ) : null}

      <LineList
        project={project}
        t={t}
        currentLineId={currentLineId}
        playingId={playId}
        busy={Boolean(busy) || running}
        onPlay={playFrom}
        onEdit={(id, text) =>
          guard("edit", async () => onProject(await api.updateLine(id, text)))
        }
        onDelete={(id) => guard("delete-line", async () => onProject(await api.deleteLine(id)))}
        onRegenerate={(id) =>
          guard("generate-line", async () => onProject(await api.generate(project.id, "line", id)))
        }
        onAdd={() => guard("add-line", async () => onProject(await api.addLine(project.id)))}
      />

      {pasteOpen ? (
        <Modal
          title={t("paste.title")}
          onClose={() => setPasteOpen(false)}
          footer={
            <>
              <button className="btn" onClick={() => setPasteOpen(false)}>
                {t("common.cancel")}
              </button>
              <button
                className="btn primary"
                onClick={() => {
                  setPasteOpen(false);
                  void guard("bulk", async () => onProject(await api.setLines(project.id, pasteText)));
                }}
              >
                {t("common.confirm")}
              </button>
            </>
          }
        >
          <p className="hint">{t("paste.hint")}</p>
          <textarea rows={12} value={pasteText} onChange={(event) => setPasteText(event.target.value)} />
        </Modal>
      ) : null}

      {clearOpen ? (
        <Modal
          title={t("clear.title")}
          onClose={() => setClearOpen(false)}
          footer={
            <>
              <button className="btn" onClick={() => setClearOpen(false)}>
                {t("common.cancel")}
              </button>
              <button
                className="btn danger"
                onClick={() => {
                  setClearOpen(false);
                  setExportResult(null);
                  void guard("clear", async () => onProject(await api.clearProject(project.id)));
                }}
              >
                {t("common.confirm")}
              </button>
            </>
          }
        >
          <p>{t("clear.body")}</p>
        </Modal>
      ) : null}

      {normalizeOpen ? (
        <Modal
          title={t("normalize.title")}
          onClose={() => setNormalizeOpen(false)}
          footer={
            <>
              <button className="btn" onClick={() => setNormalizeOpen(false)}>
                {t("common.cancel")}
              </button>
              <button
                className="btn primary"
                onClick={() => {
                  setNormalizeOpen(false);
                  void guard("normalize", async () => onProject(await api.normalize(project.id)));
                }}
              >
                {t("common.confirm")}
              </button>
            </>
          }
        >
          <p>{t("normalize.body")}</p>
          {!geminiReady ? <p className="warn">{t("gemini.createKeyFirst")}</p> : null}
        </Modal>
      ) : null}
    </section>

      {playMode === "playing" && playId && currentLine ? (
        <NowPlaying
          audioRef={audioRef}
          volumeRef={volumeRef}
          playId={playId}
          text={currentLine.text}
          t={t}
          onStop={stopAudio}
        />
      ) : null}
    </>
  );
}

// Player in basso: tempo/pausa/durata sono stato locale a questo componente,
// così gli eventi timeupdate (~4/s) non re-renderizzano tutta la vista
// progetto e la lista righe. L'elemento audio resta di proprietà del padre.
function NowPlaying({
  audioRef,
  volumeRef,
  playId,
  text,
  t,
  onStop,
}: {
  audioRef: { current: HTMLAudioElement | null };
  volumeRef: { current: number };
  playId: string;
  text: string;
  t: T;
  onStop: () => void;
}) {
  const [currentTime, setCurrentTime] = useState(0);
  const [audioDuration, setAudioDuration] = useState(0);
  const [paused, setPaused] = useState(false);
  const [volume, setVolume] = useState(volumeRef.current);

  useEffect(() => {
    const audio = audioRef.current;
    if (!audio) return;
    setCurrentTime(0);
    setAudioDuration(0);
    const onTime = () => {
      setCurrentTime(audio.currentTime);
      if (audio.duration) setAudioDuration(audio.duration);
    };
    const onPlay = () => setPaused(false);
    const onPause = () => setPaused(true);
    audio.addEventListener("timeupdate", onTime);
    audio.addEventListener("play", onPlay);
    audio.addEventListener("pause", onPause);
    onTime();
    return () => {
      audio.removeEventListener("timeupdate", onTime);
      audio.removeEventListener("play", onPlay);
      audio.removeEventListener("pause", onPause);
    };
  }, [audioRef, playId]);

  const togglePause = () => {
    const audio = audioRef.current;
    if (!audio) return;
    if (audio.paused) void audio.play().catch(() => undefined);
    else audio.pause();
  };

  const seek = (event: React.ChangeEvent<HTMLInputElement>) => {
    const audio = audioRef.current;
    if (!audio) return;
    const value = Number(event.target.value);
    audio.currentTime = value;
    setCurrentTime(value);
  };

  const changeVolume = (event: React.ChangeEvent<HTMLInputElement>) => {
    const value = Number(event.target.value);
    volumeRef.current = value;
    setVolume(value);
    if (audioRef.current) audioRef.current.volume = value;
  };

  return (
    <div className="audio-player">
      <div className="audio-player-info">{text}</div>
      <div className="audio-player-bar">
        <input
          type="range"
          min="0"
          max={audioDuration > 0 ? audioDuration : 100}
          value={currentTime}
          onChange={seek}
        />
        <span className="audio-player-time">
          {formatDuration(currentTime)} / {formatDuration(audioDuration > 0 ? audioDuration : 0)}
        </span>
      </div>
      <div className="audio-player-controls">
        <button
          className="icon-btn"
          title={paused ? t("common.resume") : t("common.pause")}
          onClick={togglePause}
        >
          {paused ? "▶" : "⏸"}
        </button>
        <button className="icon-btn danger" title={t("common.stop")} onClick={onStop}>
          ⏹
        </button>
        <span className="audio-player-muted">🔊</span>
        <input
          type="range"
          min="0"
          max="1"
          step="0.1"
          value={volume}
          onChange={changeVolume}
          className="audio-player-volume"
        />
      </div>
    </div>
  );
}
