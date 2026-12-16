import type { ExportResult, Project, Status, TokenizerTest, Voice } from "./types";

/** Pagina di Google AI Studio per creare/visualizzare le chiavi API Gemini. */
export const GEMINI_API_KEY_URL = "https://aistudio.google.com/apikey";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init);
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      if (body && typeof body.detail === "string") message = body.detail;
      else if (body && Array.isArray(body.detail)) {
        // Errori di validazione 422: detail è un array di {msg, ...}
        message = body.detail.map((d: { msg?: string }) => d?.msg ?? String(d)).join("; ");
      }
    } catch {
      /* risposta non JSON */
    }
    throw new Error(message);
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

const json = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "content-type": "application/json" },
  body: JSON.stringify(body),
});

export const api = {
  status: () => request<Status>("/api/status"),
  loadModel: () => request<Status["engine"]>("/api/model/load", { method: "POST" }),
  setPromptCacheSize: (size: number) =>
    request<{ prompt_cache_size: number }>("/api/engine/prompt-cache-size", json({ size })),
  runGc: () =>
    request<{ deleted_files: number; freed_bytes: number }>("/api/admin/gc", { method: "POST" }),
  setGeminiKey: (apiKey: string) =>
    request<{ gemini_ready: boolean }>("/api/settings/gemini-key", json({ api_key: apiKey })),
  testTokenizer: (voiceId?: string | null) =>
    request<TokenizerTest>(`/api/engine/tokenizer/test`, json({ voice_id: voiceId ?? null })),

  voices: () => request<Voice[]>("/api/voices"),
  createVoice: (name: string) => request<Voice>("/api/voices", json({ name })),
  updateVoice: (id: string, patch: { name?: string; ref_text?: string; normalize?: boolean | number }) =>
    request<Voice>(`/api/voices/${id}`, {
      method: "PATCH",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(patch),
    }),
  deleteVoice: (id: string) => request<{ ok: boolean }>(`/api/voices/${id}`, { method: "DELETE" }),
  uploadSegments: async (voiceId: string, files: FileList | File[]) => {
    const form = new FormData();
    Array.from(files).forEach((file) => form.append("files", file));
    return request<{ added: unknown[]; voice: Voice }>(`/api/voices/${voiceId}/segments`, {
      method: "POST",
      body: form,
    });
  },
  deleteSegment: (voiceId: string, segmentId: string) =>
    request<{ ok: boolean }>(`/api/voices/${voiceId}/segments/${segmentId}`, { method: "DELETE" }),
  toggleSegment: (voiceId: string, segmentId: string, enabled: boolean) =>
    request<{ ok: boolean }>(`/api/voices/${voiceId}/segments/${segmentId}`, {
      method: "PATCH",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ enabled }),
    }),
  reorderSegments: (voiceId: string, ids: string[]) =>
    request<{ ok: boolean }>(`/api/voices/${voiceId}/segments/reorder`, json({ ids })),
  buildMaster: (voiceId: string) => request<Voice>(`/api/voices/${voiceId}/master`, { method: "POST" }),
  transcribeVoice: (voiceId: string) =>
    request<Voice>(`/api/voices/${voiceId}/transcribe`, { method: "POST" }),

  projects: () => request<Project[]>("/api/projects"),
  project: (id: string) => request<Project>(`/api/projects/${id}`),
  createProject: (name: string, voiceId: string | null) =>
    request<Project>("/api/projects", json({ name, voice_id: voiceId })),
  updateProject: (id: string, patch: Partial<Project>) =>
    request<Project>(`/api/projects/${id}`, {
      method: "PATCH",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(patch),
    }),
  deleteProject: (id: string) => request<{ ok: boolean }>(`/api/projects/${id}`, { method: "DELETE" }),

  setLines: (projectId: string, text: string) =>
    request<Project>(`/api/projects/${projectId}/lines/bulk`, json({ text })),
  addLine: (projectId: string, text = "") =>
    request<Project>(`/api/projects/${projectId}/lines`, json({ text })),
  updateLine: (lineId: string, text: string) =>
    request<Project>(`/api/lines/${lineId}`, {
      method: "PATCH",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ text }),
    }),
  deleteLine: (lineId: string) => request<Project>(`/api/lines/${lineId}`, { method: "DELETE" }),
  clearProject: (projectId: string) =>
    request<Project>(`/api/projects/${projectId}/clear`, { method: "POST" }),

  generate: (projectId: string, mode: "missing" | "all" | "line", lineId?: string) =>
    request<Project>(`/api/projects/${projectId}/generate`, json({ mode, line_id: lineId ?? null })),
  stop: (projectId: string) => request<Project>(`/api/projects/${projectId}/stop`, { method: "POST" }),
  normalize: (projectId: string) =>
    request<Project>(`/api/projects/${projectId}/normalize`, { method: "POST" }),
  exportProject: (projectId: string) =>
    request<ExportResult>(`/api/projects/${projectId}/export`, { method: "POST" }),
};
