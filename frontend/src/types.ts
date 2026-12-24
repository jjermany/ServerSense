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
export type ShareScanStatus = "not_configured" | "pending" | "scanning" | "ready" | "failed";
export type ShareScanInterval = "manual" | "daily" | "weekly";
export type ShareScanLayout = "unraid_disks" | "user_shares";
export type ScanProgress = {
  phase: "connecting" | "measuring" | "checking";
  /** Null while the length of this phase cannot be estimated. */
  percent: number | null;
  current_share: string | null;
  items_checked: number;
  expected_items: number | null;
  measured_bytes: number;
  expected_bytes: number | null;
  /** What the "checking" phase is doing, and how much of it is done. */
  check_step?: "history" | "judging" | "files" | null;
  check_done?: number;
  check_total?: number | null;
  /** Null until there is enough to estimate from. */
  seconds_left?: number | null;
  elapsed_seconds: number;
};
export type FileAccess = "read_only" | "allow_delete";
export type ShareUsageConfig = {
  enabled: boolean;
  path: string;
  interval: ShareScanInterval;
  excluded_shares: string[];
  scan_status: ShareScanStatus;
  scan_requested: boolean;
  scan_progress?: ScanProgress | null;
  file_access?: FileAccess;
  /** Null while file access is read-only. */
  storage_writable?: boolean | null;
  /** What to change in the container when it is false. */
  storage_help?: string | null;
  scan_failure: string | null;
  scan_failure_share: string | null;
  scan_captured_at: string | null;
  scan_duration_seconds: number | null;
  layout: ShareScanLayout | null;
  share_count: number | null;
  file_count: number | null;
  total_bytes: number | null;
};
export type ShareFileCategory = "video" | "audio" | "image" | "archive" | "disk_image" | "other";
export type ShareUsageRow = {
  name: string;
  bytes: number;
  file_count: number;
  array_bytes: number;
  pool_bytes: number;
  single_link_bytes: number;
  hardlinked_bytes: number;
  counted_elsewhere_bytes: number;
  folder_count: number;
  categories: { category: ShareFileCategory; bytes: number }[];
  folders: { name: string; bytes: number; file_count: number }[];
  folders_truncated: boolean;
};
/** Present only once a scan has completed. */
export type ShareUsageResults = {
  captured_at: string | null;
  layout: ShareScanLayout;
  layout_note: string;
  excluded_shares: string[];
  total_bytes: number;
  file_count: number;
  unreadable_directories: number;
  volumes: { name: string; scope: "array" | "pool" | "combined"; bytes: number; file_count: number }[];
  share_count: number;
  shares: ShareUsageRow[];
  hardlinks: {
    linked_file_count: number;
    extra_link_bytes: number;
    share_pairs: { shares: string[]; file_count: number; shared_bytes: number }[];
    truncated: boolean;
  };
  possible_duplicates: {
    file_count: number;
    extra_bytes: number;
    share_pairs: { shares: string[]; size_matches: number; extra_bytes: number }[];
    examples: { file_bytes: number; locations: string[] }[];
    truncated: boolean;
  };
  largest_files: { location: string; category: ShareFileCategory; bytes: number }[];
  evidence_note: string;
  array_bytes?: number;
  pool_bytes?: number;
  array_used_bytes?: number;
  array_unaccounted_bytes?: number;
};
export type DownloadItem = {
  id: string;
  name: string;
  titles: string[];
  safe: boolean;
  in_qbittorrent: boolean;
  reclaimable_bytes: number;
  file_count: number;
  seeding_days: number | null;
  ratio: number | null;
  unchanged_days?: number;
  reasons: string[];
};
export type DownloadTotal = { count: number; bytes: number };
export type DownloadCleanup = {
  status: string;
  guidance?: string;
  captured_at?: string | null;
  scan_running_or_queued?: boolean;
  delete_allowed?: boolean;
  safe?: DownloadTotal;
  leftover?: DownloadTotal;
  review?: DownloadTotal;
  not_in_qbittorrent?: DownloadTotal;
  review_reasons?: (DownloadTotal & { reason: string })[];
  plex?: "ready" | "not_configured" | "unavailable";
  plex_note?: string;
  unmatched_torrents?: number;
  unavailable_managers?: string[];
  search_incomplete?: boolean;
  truncated?: boolean;
  safe_items?: DownloadItem[];
  leftover_items?: DownloadItem[];
  review_items?: DownloadItem[];
};
export type DownloadCommands = {
  commands: { kind: "qbittorrent" | "files" | "leftovers"; count: number; bytes: number; command: string }[];
  skipped: number;
};
export type DownloadRemoval = {
  state: "none" | "running" | "finished";
  current?: string | null;
  total?: number;
  done?: number;
  removed?: number;
  removed_bytes?: number;
  skipped_count?: number;
  skipped?: { name: string; reason: string }[];
  stopped?: string | null;
  /** ServerSense stopped before the end was recorded, so the counts mean nothing. */
  interrupted?: boolean;
  finished_at?: string;
};
export type ShareUsage = {
  status: ShareScanStatus;
  scan_running_or_queued: boolean;
  scan_progress?: ScanProgress;
  guidance?: string;
  failure?: string;
  failure_share?: string;
} & Partial<ShareUsageResults>;
