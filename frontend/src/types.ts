// Shared shapes for the Antwan backend. Mirrors the JSON the FastAPI routes return.
// Fields the UI does not read are left out; unknown keys are allowed via the index signature.

export type JobStatus = "queued" | "running" | "completed" | "failed" | "cancelled";

export interface Job {
  id: string;
  mode: string;
  prompt: string;
  negative_prompt?: string;
  model_type?: string;
  resolution?: string;
  video_length?: number;
  num_inference_steps?: number;
  seed?: number;
  /** UI status; the worker's `succeeded` is mapped to `completed` at the API boundary. */
  status: JobStatus | string;
  /** Raw worker status, kept for anything that needs the exact word. */
  status_raw?: string;
  progress?: number;
  stage?: string;
  input_names?: string[];
  output_names?: string[];
  /** Poster thumbnail per video basename (extracted at generation time). */
  posters?: Record<string, string>;
  is_public?: boolean;
  settings_json?: string;
  series_id?: string;
  series_title?: string;
  shot_index?: number;
  shot_count?: number;
  error?: string;
  created_at: string;
  updated_at: string;
  [key: string]: unknown;
}

export interface OrisMessage {
  id?: string | number;
  role: "user" | "assistant" | "system" | string;
  content: string;
  created_at?: string;
  [key: string]: unknown;
}

export interface OrisSession {
  id: string;
  title: string;
  created_at?: string;
  updated_at?: string;
  messages?: OrisMessage[];
  [key: string]: unknown;
}

export interface NodeBlock {
  id: string;
  kind: string;
  params: Record<string, unknown>;
}

export interface NodeParamSpec {
  name: string;
  label?: string;
  type: "text" | "select" | "int" | "float" | string;
  default?: unknown;
  required?: boolean;
  min?: number;
  max?: number;
  options?: string[];
}

export interface NodeBlockSpec {
  label: string;
  category: "events" | "input" | "make" | "edit" | string;
  color: string;
  params: NodeParamSpec[];
  accepts?: string[];
  produces?: string;
}

export type NodeKinds = Record<string, NodeBlockSpec>;

export interface NodeError {
  message: string;
  block: number | null;
}

export interface NodeCheck {
  ok: boolean;
  blocks?: NodeBlock[];
  errors: NodeError[];
}

export interface NodeGraph {
  id: string;
  name: string;
  blocks: NodeBlock[];
  schedule_cron?: string;
  schedule_enabled?: boolean;
  next_run_at?: string | null;
  created_at?: string;
  updated_at?: string;
}

export type RunStatus = "running" | "succeeded" | "failed";

export interface RunStep {
  block?: number;
  kind: string;
  status: string;
  mode?: string;
  job_id?: string;
  output?: string;
}

export interface NodeRun {
  id: string;
  graph_id: string;
  status: RunStatus | string;
  steps: RunStep[];
  output: { kind?: "video" | "image"; path?: string } | Record<string, never>;
  error: NodeError | Record<string, never> | null;
  created_at?: string;
  updated_at?: string;
}

export interface Credentials {
  mode?: string;
  colab_url?: string;
  colab_url_set?: boolean;
  colab_token_set?: boolean;
  llm_key_set?: boolean;
  llm_base_url?: string;
  llm_model?: string;
  llm_fallback_model?: string;
  tela_vram_budget?: string;
  [key: string]: unknown;
}

export interface User {
  id: number;
  email: string;
  is_verified?: boolean;
  is_admin?: boolean;
  created_at?: string;
}

export interface PlanInfo {
  key: string;
  label: string;
  price_usd: number;
  jobs_per_day: number;
  concurrent_jobs: number;
  oris_messages_per_day: number;
}

export interface Subscription {
  plan: string;
  label: string;
  price_usd: number;
  status: string;
  period_end?: string | null;
  /** Provider checkout hand-off (present when a real provider is configured). */
  checkout_url?: string;
  unlimited?: boolean;
  limits: {
    jobs_per_day: number;
    concurrent_jobs: number;
    oris_messages_per_day: number;
  } | null;
  usage: {
    jobs_today: number;
    oris_messages_today: number;
    active_jobs: number;
  };
}

export interface AdminUser {
  id: number;
  email: string;
  is_admin: boolean;
  is_disabled: boolean;
  created_at?: string;
  plan: string;
  subscription_status: string;
  jobs_today: number;
}

export interface AdminOverview {
  users: number;
  admins: number;
  disabled: number;
  pro_subscriptions: number;
  jobs_today: number;
}

export interface UsageDay {
  date: string;
  jobs: number;
  oris_messages: number;
}

export interface AuditEvent {
  id: number;
  user_id: number | null;
  actor_email: string;
  action: string;
  target: string;
  detail: string;
  created_at: string;
}

export interface ShowcaseJob {
  id: string;
  prompt: string;
  mode: string;
  model_type: string;
  /** Friendly catalog title ("MiniMax H3 FL2VA Pruned"); falls back to the raw id. */
  model_name?: string;
  resolution: string;
  created_at: string;
  outputs: string[];
  poster?: string | null;
}

export interface Health {
  ok?: boolean;
  queue?: {
    worker_alive?: boolean;
    workers?: number;
    workers_alive?: number;
    counts?: Record<string, number>;
  };
  [key: string]: unknown;
}

/** A named Antwan preset or Oris template: a mode plus model settings. */
export interface Preset {
  id?: string;
  name: string;
  mode?: string;
  model_type?: string;
  resolution?: string;
  video_length?: number;
  steps?: number;
  prompt_suffix?: string;
  [key: string]: unknown;
}

export interface ModelInfo {
  model_type?: string;
  name?: string;
  mode?: string;
  [key: string]: unknown;
}

export type OrisTemplate = Preset;

export interface PipelineBundleResult {
  bundle_dir: string;
  wangp_root: string | null;
  files: number;
  external_fetched: string[];
  version: string | null;
  install_command: string;
  [key: string]: unknown;
}

export interface PipelineBundleStatus {
  state: "idle" | "running" | "succeeded" | "failed";
  message: string;
  result: PipelineBundleResult | null;
  started_at: string | null;
  finished_at: string | null;
  [key: string]: unknown;
}
