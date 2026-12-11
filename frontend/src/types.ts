export type Disk = {
  id: string;
  sampled_at: string;
  name: string;
  role: string;
  manufacturer: string | null;
  model: string;
  serial: string;
  interface: string | null;
  total_bytes: number;
  used_bytes: number;
  temperature_c: number | null;
  smart_status: string;
  smart_attributes: Record<string, number>;
};
export type Container = {
  id: string;
  sampled_at?: string;
  name: string;
  image: string;
  status: string;
  health: string | null;
  uptime_seconds: number | null;
  last_state_change: string | null;
  cpu_percent: number | null;
  memory_bytes: number | null;
  restart_count: number;
};
export type Alert = {
  id: number;
  severity: string;
  type: string;
  title: string;
  message: string;
  created_at: string;
  active?: boolean;
  acknowledged_at?: string | null;
  dismissed_at?: string | null;
  resolved_at?: string | null;
};
export type Pool = {
  name: string;
  filesystem: string | null;
  status: string;
  device_count: number;
  devices: string[];
  total_bytes: number;
  used_bytes: number;
  free_bytes: number;
  raw_bytes: number;
};
export type Dashboard = {
  updated_at: string | null;
  timezone: string;
  summary_status?: DashboardSummaryStatus;
  server: {
    name: string;
    array_status: string;
    uptime_seconds: number | null;
    pools: Pool[];
  };
  storage: {
    sampled_at: string | null;
    total_bytes: number;
    used_bytes: number;
    free_bytes: number;
    days_remaining: number | null;
    growth_bytes_per_day: number | null;
  };
  system: {
    sampled_at: string | null;
    cpu_percent: number | null;
    memory_percent: number | null;
    load_1m: number | null;
    network_rx_bytes_per_second: number | null;
    network_tx_bytes_per_second: number | null;
    network_sample_interval_seconds: number | null;
  };
  disks: Disk[];
  containers: Container[];
  alerts: Alert[];
  insights: {
    severity: string;
    title: string;
    message: string;
    source: string;
    model?: string;
    kind?: string;
    generated_at?: string;
  }[];
  demo_mode: boolean;
};
export type DashboardSummaryStatus = {
  status: "disabled" | "unconfigured" | "running" | "waiting" | "queued" | "no_data" | "cooldown" | "ready" | "pending";
  message: string;
  can_refresh: boolean;
  retry_at: string | null;
  last_failure_category: string | null;
  last_failure_at: string | null;
  failure_guidance?: string | null;
  generated_at: string | null;
};
export type StoragePoint = {
  timestamp: string;
  total_bytes: number;
  used_bytes: number;
  free_bytes: number;
  projected: boolean;
};
export type AIProvider = "disabled" | "ollama" | "openai_compatible" | "codex";
export type AIModelTarget = "primary" | "fallback";
export type AIConfig = {
  provider: string;
  model: string;
  endpoint: string;
  api_key_configured: boolean;
  reasoning_effort?: string | null;
  fallback_provider?: string;
  fallback_model?: string;
  fallback_endpoint?: string;
  fallback_api_key_configured?: boolean;
  fallback_reasoning_effort?: string | null;
  conversation_retention_days: number;
  response_timeout_seconds: number;
  notify_long_running_jobs: boolean;
  browser_notifications: boolean;
  proactive_insights: boolean;
  dashboard_summaries: boolean;
};
export type AIModelOption = { id: string; supports_tools?: boolean | null };
export type AIContextSource = "dynamic" | "loaded" | "modelfile" | "model_max" | "default" | "provider" | "unknown";
export type AIModelInfo = {
  model: string;
  reasoning_options: string[];
  default_reasoning: string | null;
  context_length: number | null;
  context_source: AIContextSource;
  supports_tools: boolean | null;
};
