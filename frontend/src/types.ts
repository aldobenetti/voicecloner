export interface Segment {
  id: string;
  voice_id: string;
  path: string;
  original_name: string | null;
  position: number;
  enabled: number;
  duration: number | null;
  created_at: string;
}

export interface Voice {
  id: string;
  name: string;
  ref_text: string;
  master_path: string | null;
  master_sha: string | null;
  master_duration: number | null;
  prompt_seconds: number | null;
  normalize: number;
  created_at: string;
  updated_at: string;
  segments: Segment[];
  has_master: boolean;
  ready: boolean;
}

export interface Line {
  id: string;
  seq: number;
  text: string;
  status: "idle" | "running" | "valid" | "error" | string;
  error: string | null;
  duration: number | null;
  prompt_seconds: number | null;
  prompt_cache_hit: boolean | null;
  infer_seconds: number | null;
  decode_seconds: number | null;
  gen_seconds: number | null;
  valid: boolean;
}

export interface Job {
  id: string;
  project_id: string;
  kind: string;
  state: "queued" | "running" | "done" | "cancelled" | "error" | "interrupted";
  total: number;
  done: number;
  current_line_id: string | null;
  message: string | null;
  created_at: string;
  updated_at: string;
}

export interface Project {
  id: string;
  name: string;
  voice_id: string | null;
  language: string;
  num_step: number;
  speed: number;
  gap_ms: number;
  created_at: string;
  updated_at: string;
  lines: Line[];
  valid_count: number;
  total_count: number;
  job: Job | null;
  last_job: Job | null;
}

export interface EngineStatus {
  loaded: boolean;
  loading: boolean;
  error: string | null;
  device: string;
  dtype: string;
  tokenizer_dtype: string;
  model_present: boolean;
}

export interface GpuInfo {
  allocated_gb: number;
  reserved_gb: number;
  free_gb: number;
  total_gb: number;
}

export interface TokenizerTest {
  tokenizer_dtype: string;
  seconds: number;
  audio_seconds: number;
  source_seconds: number;
  rms: number;
  peak: number;
  correlation: number;
  nan_samples: number;
  clip_ratio: number;
  file: string;
  vram: GpuInfo | null;
}

export interface Status {
  model_dir: string;
  model_present: boolean;
  gemini_ready: boolean;
  ffmpeg: string;
  sample_rate: number;
  export_sample_rate: number;
  export_bitrate: string;
  gemini_model: string;
  engine: EngineStatus;
  gpu: GpuInfo | null;
  prompt_cache_size: number;
}

export interface ExportResult {
  path: string;
  name: string;
  duration: number;
  lines: number;
  size: number;
}
