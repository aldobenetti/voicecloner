import { useEffect, useMemo, useState } from "react";
import { api } from "./api";
import { ProjectView } from "./components/ProjectView";
import { VoiceModal } from "./components/VoiceModal";
import { translate, type Lang } from "./i18n";
import type { Project, Status, Voice } from "./types";

export default function App() {
  const [lang, setLang] = useState<Lang>(() => (localStorage.getItem("vc.lang") as Lang) || "it");
  const [status, setStatus] = useState<Status | null>(null);
  const [voices, setVoices] = useState<Voice[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);
  const [activeId, setActiveId] = useState<string | null>(() => localStorage.getItem("vc.project"));
  const [project, setProject] = useState<Project | null>(null);
  const [voiceModal, setVoiceModal] = useState<string | null>(null);
  const [toast, setToast] = useState<{ kind: "ok" | "error"; text: string } | null>(null);

  const t = useMemo(() => (key: string, vars?: Record<string, string | number>) => translate(lang, key, vars), [lang]);

  useEffect(() => {
    localStorage.setItem("vc.lang", lang);
    document.documentElement.lang = lang;
  }, [lang]);

  useEffect(() => {
    if (activeId) localStorage.setItem("vc.project", activeId);
    else localStorage.removeItem("vc.project");
  }, [activeId]);

  useEffect(() => {
    if (!toast) return;
    const timer = setTimeout(() => setToast(null), 4000);
    return () => clearTimeout(timer);
  }, [toast]);

  useEffect(() => {
    let active = true;
    let timer: number | undefined;
    const tick = async () => {
      try {
        const next = await api.status();
        if (!active) return;
        setStatus(next);
        timer = window.setTimeout(tick, next.engine.loading ? 2000 : 10000);
      } catch {
        /* il server può essere ancora in avvio */
        if (active) timer = window.setTimeout(tick, 2000);
      }
    };
    void tick();
    return () => {
      active = false;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, []);

  useEffect(() => {
    void (async () => {
      try {
        const [voiceList, projectList] = await Promise.all([api.voices(), api.projects()]);
        setVoices(voiceList);
        setProjects(projectList);
        setActiveId((current) => current ?? projectList[0]?.id ?? null);
      } catch (error) {
        setToast({ kind: "error", text: (error as Error).message });
      }
    })();
  }, []);

  useEffect(() => {
    if (!activeId) {
      setProject(null);
      return;
    }
    let cancelled = false;
    void (async () => {
      try {
        const loaded = await api.project(activeId);
        if (!cancelled) setProject(loaded);
      } catch {
        if (!cancelled) {
          // progetto salvato in localStorage ma non più esistente
          setProject(null);
          setActiveId(null);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [activeId]);

  useEffect(() => {
    if (activeId || projects.length === 0) return;
    setActiveId(projects[0].id);
  }, [activeId, projects]);

  const jobState = project?.job?.state;
  useEffect(() => {
    if (!project) return;
    if (jobState !== "queued" && jobState !== "running") return;
    const id = project.id;
    let active = true;
    let timer: number | undefined;
    const tick = async () => {
      try {
        const fresh = await api.project(id);
        if (!active) return;
        setProject(fresh);
        setProjects((list) => list.map((item) => (item.id === id ? { ...item, valid_count: fresh.valid_count, total_count: fresh.total_count } : item)));
      } catch {
        /* ignora errori di polling transitori */
      }
      if (active) timer = window.setTimeout(tick, 2000);
    };
    timer = window.setTimeout(tick, 2000);
    return () => {
      active = false;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [project?.id, jobState]);

  const showError = (message: string) => setToast({ kind: "error", text: message });

  const applyProject = (updated: Project) => {
    setProject(updated);
    setProjects((list) =>
      list.map((item) =>
        item.id === updated.id
          ? {
              ...item,
              name: updated.name,
              voice_id: updated.voice_id,
              valid_count: updated.valid_count,
              total_count: updated.total_count,
            }
          : item,
      ),
    );
  };

  const createProject = async () => {
    const name = window.prompt(t("nav.promptProject"), t("nav.newProjectDefault"));
    if (!name?.trim()) return;
    try {
      const created = await api.createProject(name.trim(), voices[0]?.id ?? null);
      setProjects((list) => [created, ...list]);
      setActiveId(created.id);
    } catch (error) {
      showError((error as Error).message);
    }
  };

  const createVoice = async () => {
    const name = window.prompt(t("nav.promptVoice"), t("nav.newVoiceDefault"));
    if (!name?.trim()) return;
    try {
      const created = await api.createVoice(name.trim());
      setVoices((list) => [...list, created]);
      setVoiceModal(created.id);
    } catch (error) {
      showError((error as Error).message);
    }
  };

  const removeProject = async () => {
    const remaining = projects.filter((item) => item.id !== activeId);
    setProjects(remaining);
    setActiveId(remaining[0]?.id ?? null);
    setProject(null);
  };

  const closeVoice = (voice: Voice) => {
    setVoices((list) => list.map((item) => (item.id === voice.id ? voice : item)));
    if (project?.voice_id === voice.id) {
      void api.project(project.id).then(setProject).catch(() => undefined);
    }
  };

  const deleteVoice = (voiceId: string) => {
    setVoices((list) => list.filter((item) => item.id !== voiceId));
    setVoiceModal(null);
    if (project) void api.project(project.id).then(setProject).catch(() => undefined);
  };

  const openVoice = voices.find((voice) => voice.id === voiceModal) ?? null;

  return (
    <div className="app">
      <aside className="sidebar">
        <div className="brand">
          <h1>{t("app.title")}</h1>
          <span>{t("app.subtitle")}</span>
        </div>

        <section className="sidebar-section">
          <header>
            <h2>{t("nav.projects")}</h2>
            <button className="icon-btn" title={t("nav.newProject")} onClick={() => void createProject()}>
              +
            </button>
          </header>
          <ul className="sidebar-list">
            {projects.map((item) => (
              <li
                key={item.id}
                className={item.id === activeId ? "active" : ""}
                onClick={() => setActiveId(item.id)}
              >
                <span className="item-name">{item.name}</span>
                <span className="item-meta">
                  {item.valid_count ?? 0}/{item.total_count ?? 0}
                </span>
              </li>
            ))}
            {projects.length === 0 ? <li className="empty">{t("project.empty")}</li> : null}
          </ul>
        </section>

        <section className="sidebar-section">
          <header>
            <h2>{t("nav.voices")}</h2>
            <button className="icon-btn" title={t("nav.newVoice")} onClick={() => void createVoice()}>
              +
            </button>
          </header>
          <ul className="sidebar-list">
            {voices.map((voice) => (
              <li key={voice.id} onClick={() => setVoiceModal(voice.id)}>
                <span className={`dot ${voice.ready ? "ok" : "warn"}`} />
                <span className="item-name">{voice.name}</span>
                <span className="item-meta">{voice.segments.length}</span>
              </li>
            ))}
            {voices.length === 0 ? <li className="empty">{t("voice.selectPrompt")}</li> : null}
          </ul>
        </section>

        <footer className="sidebar-foot">
          <div className="engine">
            <span className={`dot ${status?.engine.loaded ? "ok" : status?.model_present ? "warn" : "error"}`} />
            <span>{t("status.model")}</span>
            {status?.engine.loaded ? (
              <span className="muted">
                {t("status.modelLoaded")} · {status.engine.tokenizer_dtype === "float16" ? "tok fp16" : "tok fp32"}
              </span>
            ) : status?.engine.loading ? (
              <span className="muted">{t("status.loading")}</span>
            ) : status?.model_present ? (
              <button className="link" onClick={() => void api.loadModel().catch((error) => showError((error as Error).message))}>
                {t("status.modelLoad")}
              </button>
            ) : (
              <span className="muted">{t("status.modelMissing")}</span>
            )}
          </div>
          {status?.engine.error ? <div className="engine-error">{status.engine.error}</div> : null}
          <div className="engine">
            <span className={`dot ${status?.gpu ? "ok" : "warn"}`} />
            <span>VRAM</span>
            <span className="muted">
              {status?.gpu
                ? `${status.gpu.allocated_gb.toFixed(2)} / ${status.gpu.total_gb.toFixed(1)} GB`
                : "—"}
            </span>
          </div>
          <div className="engine">
            <span className={`dot ${status?.gemini_ready ? "ok" : "error"}`} />
            <span>{t("status.gemini")}</span>
            <span className="muted">{status?.gemini_ready ? t("status.geminiReady") : t("status.geminiMissing")}</span>
          </div>
          <div className="engine">
            <span className="dot ok" />
            <span>{t("status.export")}</span>
            <span className="muted">
              {status ? `${status.export_sample_rate / 1000} kHz · ${status.export_bitrate}` : "—"}
            </span>
          </div>
          <div className="lang">
            <button className={lang === "it" ? "active" : ""} onClick={() => setLang("it")}>
              IT
            </button>
            <button className={lang === "en" ? "active" : ""} onClick={() => setLang("en")}>
              EN
            </button>
          </div>
        </footer>
      </aside>

      <main className="main">
        {project ? (
          <ProjectView
            key={project.id}
            project={project}
            voices={voices}
            status={status}
            t={t}
            onProject={applyProject}
            onDeleted={() => void removeProject()}
            onToast={(message) => setToast({ kind: "ok", text: message })}
            onError={showError}
          />
        ) : (
          <div className="placeholder">
            <h2>{t("app.title")}</h2>
            <p>{t("project.empty")}</p>
            <button className="btn primary" onClick={() => void createProject()}>
              {t("nav.newProject")}
            </button>
          </div>
        )}
      </main>

      {openVoice ? (
        <VoiceModal
          voice={openVoice}
          geminiReady={status?.gemini_ready ?? false}
          t={t}
          onClose={() => setVoiceModal(null)}
          onChange={closeVoice}
          onDeleted={() => deleteVoice(openVoice.id)}
          onError={showError}
        />
      ) : null}

      {toast ? <div className={`toast ${toast.kind}`}>{toast.text}</div> : null}
    </div>
  );
}
