import { nonCredentialInput } from "../autofill";
import { FormEvent, useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  Bell,
  Bot,
  CheckCircle2,
  Database,
  Download,
  LoaderCircle,
  Plus,
  Plug,
  RefreshCw,
  Save,
  ShieldCheck,
  SlidersHorizontal,
  Trash2,
} from "lucide-react";
import { api } from "../api";
import { Card, PageHeader } from "../components/UI";
import SecuritySettings from "../components/SecuritySettings";
import CodexSettings from "../components/CodexSettings";
import CodexModelPicker from "../components/CodexModelPicker";
import { useTimeZone } from "../timeZoneContext";
import { formatDateTime } from "../timeFormat";
type AIConfig = {
  provider: string;
  model: string;
  endpoint: string;
  api_key_configured: boolean;
  fallback_provider?: string;
  fallback_model?: string;
  fallback_endpoint?: string;
  fallback_api_key_configured?: boolean;
  fallback_context_window?: number;
  fallback_temperature?: number;
  fallback_timeout_seconds?: number;
  fallback_tool_calling?: string;
  context_window: number;
  temperature: number;
  timeout_seconds: number;
  max_tool_calls: number;
  codex_reasoning_effort?: string;
  fallback_codex_reasoning_effort?: string;
  max_output_tokens: number;
  tool_calling: "auto" | "native" | "curated_context";
  background_threshold_seconds: number;
  max_runtime_seconds: number;
  max_concurrent_jobs: number;
  max_queued_jobs: number;
  max_context_chars: number;
  max_telemetry_chars: number;
  conversation_retention_days: number;
  notify_long_running_jobs: boolean;
  browser_notifications: boolean;
  proactive_insights: boolean;
  dashboard_summaries: boolean;
};
type AlertConfig = {
  free_percent_threshold: number;
  forecast_days_threshold: number;
  temperature_c_threshold: number;
  notify_storage_low: boolean;
  notify_forecast_low: boolean;
  notify_disk_smart: boolean;
  notify_disk_temperature: boolean;
  notify_container_stopped: boolean;
  notify_sense_jobs: boolean;
  webhook_enabled: boolean;
  webhook_configured: boolean;
  discord_enabled: boolean;
  discord_webhook_url_configured: boolean;
  pushover_enabled: boolean;
  pushover_user_key_configured: boolean;
  pushover_app_token_configured: boolean;
  email_enabled: boolean;
  smtp_host: string;
  smtp_port: number;
  smtp_security: "starttls" | "tls" | "none";
  smtp_username_configured: boolean;
  smtp_password_configured: boolean;
  email_from: string;
  email_to: string;
};
type GeneralConfig = {
  server_name?: string;
  demo_mode?: boolean;
  timezone: string;
  timezone_source: "environment" | "settings" | "default" | "invalid_environment";
  timezone_configurable: boolean;
  timezone_warning?: string | null;
};
type IntegrationsConfig = {
  available_providers: Array<{
    key: string;
    name: string;
    description: string;
    read_only: boolean;
  }>;
  configured: Array<{
    id: number;
    provider: string;
    name: string;
    enabled: boolean;
    url: string;
    api_key_configured: boolean;
    inventory_status?: string;
    inventory_captured_at?: string | null;
    inventory_file_count?: number | null;
  }>;
};
const alertProviderValues = (alerts: AlertConfig) => ({
  notify_storage_low: alerts.notify_storage_low,
  notify_forecast_low: alerts.notify_forecast_low,
  notify_disk_smart: alerts.notify_disk_smart,
  notify_disk_temperature: alerts.notify_disk_temperature,
  notify_container_stopped: alerts.notify_container_stopped,
  notify_sense_jobs: alerts.notify_sense_jobs,
  webhook_enabled: alerts.webhook_enabled,
  discord_enabled: alerts.discord_enabled,
  pushover_enabled: alerts.pushover_enabled,
  email_enabled: alerts.email_enabled,
  smtp_host: alerts.smtp_host,
  smtp_port: alerts.smtp_port,
  smtp_security: alerts.smtp_security,
  email_from: alerts.email_from,
  email_to: alerts.email_to,
});
const secretPlaceholder = (configured: boolean, empty: string) =>
  configured ? "Configured — leave blank to keep" : empty;

type ActionStatus = {
  phase: "pending" | "success" | "error";
  message: string;
};

function ActionFeedback({ status }: { status?: ActionStatus }) {
  if (!status || status.phase === "pending") return null;
  return (
    <div
      className={`action-feedback ${status.phase}`}
      role={status.phase === "error" ? "alert" : "status"}
      aria-live="polite"
    >
      {status.message}
    </div>
  );
}

function TestNotificationButton({
  label,
  status,
  onTest,
}: {
  label: string;
  status?: ActionStatus;
  onTest: (provider: string) => Promise<void>;
}) {
  const providerName = label.charAt(0).toUpperCase() + label.slice(1);
  return (
    <div className="notification-test-action">
      <button
        type="button"
        className="secondary notification-test"
        onClick={() => void onTest(label)}
        disabled={status?.phase === "pending"}
      >
        {status?.phase === "pending" && (
          <LoaderCircle className="spin" size={16} />
        )}
        {status?.phase === "pending"
          ? `Testing ${providerName}…`
          : `Test ${providerName}`}
      </button>
      <ActionFeedback status={status} />
    </div>
  );
}
const settingsSections = [
  { id: "monitoring", label: "General", description: "Server & display", icon: <SlidersHorizontal /> },
  { id: "security", label: "Security", description: "Account & MFA", icon: <ShieldCheck /> },
  { id: "ai", label: "SENSE AI", description: "Models & automation", icon: <Bot /> },
  { id: "alerts", label: "Alerts", description: "Thresholds & categories", icon: <Bell /> },
  { id: "notifications", label: "Notifications", description: "Delivery providers", icon: <Bell /> },
  { id: "integrations", label: "Integrations", description: "Sonarr & Radarr", icon: <Plug /> },
  { id: "advanced", label: "Maintenance", description: "Backups & diagnostics", icon: <Database /> },
];
const sectionFromHash = () => {
  const hash = window.location.hash.slice(1);
  const id = hash.startsWith("ai-") ? "ai" : hash;
  return settingsSections.some((section) => section.id === id) ? id : "monitoring";
};

const MANUAL_MODEL_OPTION = "__custom__";

export default function SettingsPage() {
  const { timeZone, setTimeZone } = useTimeZone();
  const [config, setConfig] = useState<AIConfig>();
  const [model, setModel] = useState("");
  const [fallbackModel, setFallbackModel] = useState("");
  const [fallbackProvider, setFallbackProvider] = useState("disabled");
  const [selectedProvider, setSelectedProvider] = useState("disabled");
  const [alerts, setAlerts] = useState<AlertConfig>();
  const [general, setGeneral] = useState<GeneralConfig>();
  const [integrations, setIntegrations] = useState<IntegrationsConfig>();
  const [actions, setActions] = useState<Record<string, ActionStatus>>({});
  const [models, setModels] = useState<Array<{ id: string; supports_tools?: boolean | null }>>([]);
  const [manualModel, setManualModel] = useState(false);
  const [loadState, setLoadState] = useState<"loading" | "ready" | "error">("loading");
  const [loadError, setLoadError] = useState("");
  const [activeSection, setActiveSection] = useState(sectionFromHash);

  const loadSettings = useCallback(async () => {
    setLoadState("loading");
    setLoadError("");
    try {
      const [ai, alertConfig, generalConfig, integrationsConfig] = await Promise.all([
        api<AIConfig>("/api/settings/ai"),
        api<AlertConfig>("/api/settings/alerts"),
        api<GeneralConfig>("/api/settings/general"),
        api<IntegrationsConfig>("/api/integrations"),
      ]);
      setConfig(ai);
      setModel(ai.model);
      setFallbackModel(ai.fallback_model ?? "");
      setSelectedProvider(ai.provider);
      setFallbackProvider(ai.fallback_provider ?? "disabled");
      setAlerts(alertConfig);
      setGeneral(generalConfig);
      setIntegrations(integrationsConfig);
      setLoadState("ready");
    } catch (error) {
      setLoadError(error instanceof Error ? error.message : "Settings could not be loaded.");
      setLoadState("error");
    }
  }, []);

  useEffect(() => {
    void loadSettings();
  }, [loadSettings]);

  useEffect(() => {
    const updateSection = () => setActiveSection(sectionFromHash());
    window.addEventListener("hashchange", updateSection);
    return () => window.removeEventListener("hashchange", updateSection);
  }, []);

  if (loadState !== "ready" || !config || !alerts || !general || !integrations) {
    return (
      <div className="page settings-page">
        <PageHeader eyebrow="CONFIGURATION" title="Settings">
          <p className="page-header-note">Choose a section. Save changes in each section before leaving Settings.</p>
        </PageHeader>
        <Card className={`settings-load-state ${loadState === "error" ? "is-error" : ""}`}>
          {loadState === "loading" ? (
            <>
              <LoaderCircle className="spin" aria-hidden="true" />
              <div role="status" aria-live="polite">
                <h2>Loading settings</h2>
                <p>Retrieving the current ServerSense configuration.</p>
              </div>
            </>
          ) : (
            <>
              <AlertTriangle aria-hidden="true" />
              <div>
                <h2>Settings could not be loaded</h2>
                <p role="alert">{loadError}</p>
                <button type="button" className="secondary" onClick={() => void loadSettings()}>
                  Try again
                </button>
              </div>
            </>
          )}
        </Card>
      </div>
    );
  }
  const runAction = async <T,>(
    key: string,
    pendingMessage: string,
    request: () => Promise<T>,
    successMessage: string | ((result: T) => string),
  ) => {
    setActions((current) => ({
      ...current,
      [key]: { phase: "pending", message: pendingMessage },
    }));
    try {
      const result = await request();
      setActions((current) => ({
        ...current,
        [key]: {
          phase: "success",
          message:
            typeof successMessage === "function"
              ? successMessage(result)
              : successMessage,
        },
      }));
    } catch (error) {
      setActions((current) => ({
        ...current,
        [key]: {
          phase: "error",
          message: error instanceof Error ? error.message : "Request failed",
        },
      }));
    }
  };
  const submit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const formElement = e.currentTarget;
    const form = new FormData(formElement);
    const raw = Object.fromEntries(form);
    if (form.get("browser_notifications") === "on" && "Notification" in window && Notification.permission === "default") {
      try {
        await Notification.requestPermission();
      } catch {
        // A blocked or unsupported permission prompt must not prevent saving settings.
      }
    }
    await runAction(
      "ai-save",
      "Saving AI settings…",
      async () => {
        const updated = await api<AIConfig>("/api/settings/ai", {
          method: "PUT",
          body: JSON.stringify({
            ...raw,
            fallback_context_window: Number(raw.fallback_context_window ?? 4096),
            fallback_temperature: Number(raw.fallback_temperature ?? 0.2),
            fallback_timeout_seconds: Number(raw.fallback_timeout_seconds ?? 120),
            context_window: Number(raw.context_window),
            temperature: Number(raw.temperature),
            timeout_seconds: Number(raw.timeout_seconds),
            max_tool_calls: Number(raw.max_tool_calls),
            max_output_tokens: Number(raw.max_output_tokens),
            background_threshold_seconds: Number(raw.background_threshold_seconds),
            max_runtime_seconds: Number(raw.max_runtime_seconds),
            max_concurrent_jobs: Number(raw.max_concurrent_jobs),
            max_queued_jobs: Number(raw.max_queued_jobs),
            max_context_chars: Number(raw.max_context_chars),
            max_telemetry_chars: Number(raw.max_telemetry_chars),
            conversation_retention_days: Number(raw.conversation_retention_days),
            notify_long_running_jobs: form.get("notify_long_running_jobs") === "on",
            browser_notifications: form.get("browser_notifications") === "on",
            proactive_insights: form.get("proactive_insights") === "on",
            dashboard_summaries: form.get("dashboard_summaries") === "on",
          }),
        });
        setConfig(updated);
        window.dispatchEvent(new Event("serversense:ai-settings-updated"));
        const apiKeyInput = formElement.elements.namedItem("api_key");
        if (apiKeyInput instanceof HTMLInputElement) apiKeyInput.value = "";
        const fallbackKey = formElement.elements.namedItem("fallback_api_key");
        if (fallbackKey instanceof HTMLInputElement) fallbackKey.value = "";
        return updated;
      },
      "AI settings saved securely.",
    );
  };
  const clearApiKey = async () => {
    if (!window.confirm("Clear the saved AI API key? Other AI settings will be kept.")) return;
    await runAction(
      "ai-key-clear",
      "Clearing saved API key…",
      async () => {
        const updated = await api<AIConfig>("/api/settings/ai/api-key", {
          method: "DELETE",
        });
        setConfig(updated);
        return updated;
      },
      "Saved AI API key cleared.",
    );
  };
  const test = async () => {
    await runAction(
      "ai-test",
      "Testing model connection…",
      () => api<{ detail: string }>("/api/settings/ai/test", { method: "POST" }),
      (result) => result.detail,
    );
  };
  const discoverModels = async () => {
    await runAction(
      "ai-models",
      "Discovering provider models…",
      async () => {
        const result = await api<{ models: Array<{ id: string; supports_tools?: boolean | null }> }>(
          "/api/settings/ai/models",
        );
        setModels(result.models);
        setManualModel(false);
        return result;
      },
      (result) => `Found ${result.models.length} model${result.models.length === 1 ? "" : "s"}.`,
    );
  };
  const saveAlerts = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    const raw = Object.fromEntries(form);
    await runAction(
      "alerts-save",
      "Saving alert thresholds…",
      async () => {
        const updated = await api<AlertConfig>("/api/settings/alerts", {
          method: "PUT",
          body: JSON.stringify({
            ...alertProviderValues(alerts),
            free_percent_threshold: Number(raw.free_percent_threshold),
            forecast_days_threshold: Number(raw.forecast_days_threshold),
            temperature_c_threshold: Number(raw.temperature_c_threshold),
            notify_storage_low: form.get("notify_storage_low") === "on",
            notify_forecast_low: form.get("notify_forecast_low") === "on",
            notify_disk_smart: form.get("notify_disk_smart") === "on",
            notify_disk_temperature:
              form.get("notify_disk_temperature") === "on",
            notify_container_stopped:
              form.get("notify_container_stopped") === "on",
            notify_sense_jobs: form.get("notify_sense_jobs") === "on",
            webhook_enabled: alerts.webhook_enabled,
          }),
        });
        setAlerts(updated);
        return updated;
      },
      "Alert thresholds saved securely.",
    );
  };
  const saveTimezone = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    await runAction(
      "timezone-save",
      "Saving timezone…",
      async () => {
        const updated = await api<GeneralConfig>("/api/settings/general", {
          method: "PUT",
          body: JSON.stringify({ timezone: form.get("timezone") }),
        });
        setGeneral(updated);
        setTimeZone(updated.timezone);
        return updated;
      },
      "Timezone saved.",
    );
  };
  const saveWebhook = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    await runAction(
      "integrations-save",
      "Saving integrations…",
      async () => {
        const updated = await api<AlertConfig>("/api/settings/alerts", {
          method: "PUT",
          body: JSON.stringify({
        ...alertProviderValues(alerts),
        free_percent_threshold: alerts.free_percent_threshold,
        forecast_days_threshold: alerts.forecast_days_threshold,
        temperature_c_threshold: alerts.temperature_c_threshold,
        webhook_enabled: form.get("webhook_enabled") === "on",
        webhook_url: form.get("webhook_url"),
        discord_enabled: form.get("discord_enabled") === "on",
        discord_webhook_url: form.get("discord_webhook_url"),
        pushover_enabled: form.get("pushover_enabled") === "on",
        pushover_user_key: form.get("pushover_user_key"),
        pushover_app_token: form.get("pushover_app_token"),
        email_enabled: form.get("email_enabled") === "on",
        smtp_host: form.get("smtp_host"),
        smtp_port: Number(form.get("smtp_port")),
        smtp_security: form.get("smtp_security"),
        smtp_username: form.get("smtp_username"),
        smtp_password: form.get("smtp_password"),
        email_from: form.get("email_from"),
        email_to: form.get("email_to"),
          }),
        });
        setAlerts(updated);
        return updated;
      },
      "Notification providers saved securely.",
    );
  };
  const testNotification = async (provider: string) => {
    await runAction(
      `notification-test-${provider}`,
      `Testing ${provider}…`,
      () =>
        api<{ detail: string }>(`/api/settings/alerts/test/${provider}`, {
          method: "POST",
        }),
      (result) => result.detail,
    );
  };
  const refreshIntegrations = async () => {
    setIntegrations(await api<IntegrationsConfig>("/api/integrations"));
  };
  const saveMediaIntegration = async (
    e: FormEvent<HTMLFormElement>,
    integrationId?: number,
  ) => {
    e.preventDefault();
    const formElement = e.currentTarget;
    const form = new FormData(formElement);
    const key = integrationId ? `media-save-${integrationId}` : "media-add";
    await runAction(
      key,
      integrationId ? "Saving media manager…" : "Adding media manager…",
      async () => {
        const result = await api(
          integrationId
            ? `/api/integrations/${integrationId}`
            : "/api/integrations",
          {
            method: integrationId ? "PUT" : "POST",
            body: JSON.stringify({
              provider: form.get("provider"),
              name: form.get("name"),
              url: form.get("url"),
              api_key: form.get("api_key") || null,
              enabled: form.get("enabled") === "on",
            }),
          },
        );
        await refreshIntegrations();
        if (!integrationId) formElement.reset();
        else {
          // Never leave a submitted credential sitting in the form after saving.
          const apiKey = formElement.elements.namedItem("api_key");
          if (apiKey instanceof HTMLInputElement) apiKey.value = "";
        }
        return result;
      },
      integrationId ? "Media manager saved." : "Media manager added.",
    );
  };
  const testMediaIntegration = async (integrationId: number) => {
    await runAction(
      `media-test-${integrationId}`,
      "Testing media manager…",
      () =>
        api<{ detail: string }>(`/api/integrations/${integrationId}/test`, {
          method: "POST",
        }),
      (result) => result.detail,
    );
  };
  const deleteMediaIntegration = async (integrationId: number, name: string) => {
    if (!window.confirm(`Remove ${name} and its collected activity?`)) return;
    await runAction(
      `media-delete-${integrationId}`,
      "Removing media manager…",
      async () => {
        await api(`/api/integrations/${integrationId}`, { method: "DELETE" });
        await refreshIntegrations();
      },
      "Media manager removed.",
    );
  };
  const createBackup = async () => {
    await runAction(
      "backup",
      "Creating backup…",
      () => api<{ filename: string }>("/api/system/backup", { method: "POST" }),
      (result) => `Backup created: ${result.filename}`,
    );
  };
  return (
    <div className="page settings-page">
      <PageHeader eyebrow="CONFIGURATION" title="Settings">
        <p className="page-header-note">Choose a section. Save changes in each section before leaving Settings.</p>
      </PageHeader>
      <div className="settings-layout">
        <aside aria-label="Settings sections">
          <small>SETTINGS</small>
          {settingsSections.map((section) => (
            <a
              href={`#${section.id}`}
              aria-label={section.label}
              className={activeSection === section.id ? "active" : undefined}
              aria-current={activeSection === section.id ? "location" : undefined}
              onClick={() => setActiveSection(section.id)}
              key={section.id}
            >
              {section.icon}
              <span><b>{section.label}</b><small>{section.description}</small></span>
            </a>
          ))}
        </aside>
        <div className="settings-stack">
          <div hidden={activeSection !== "security"} role="region" aria-label="Security settings"><SecuritySettings active={activeSection === "security"} /></div>
          <Card className="settings-card" hidden={activeSection !== "ai"} aria-label="SENSE AI settings">
            <span id="ai" />
            <div className="settings-title">
              <span>
                <Bot />
              </span>
              <div>
                <h2>SENSE AI</h2>
                <p>
                  Choose the model that powers SENSE. Monitoring and
                  deterministic insights work without one.
                </p>
              </div>
            </div>
            <form {...nonCredentialInput} className="settings-form" onSubmit={submit}>
              <nav className="settings-subnav" aria-label="SENSE AI controls">
                <a href="#ai-connection">Connection</a><a href="#ai-fallback">Fallback</a><a href="#ai-behavior">Responses</a><a href="#ai-limits">Resource limits</a><a href="#ai-automation">Automation</a>
              </nav>
              <section id="ai-connection" className="settings-form-section">
                <div className="settings-section-heading">
                  <div><span>01</span><h3>Model connection</h3></div>
                  <p>Select the provider, model, and credentials SENSE should use.</p>
                </div>
                <div className="field-grid">
                  <label>
                    Provider
                    <select name="provider" value={selectedProvider} onChange={(event) => { setSelectedProvider(event.target.value); setModels([]); }}>
                      <option value="disabled">Built-in deterministic mode</option>
                      <option value="ollama">Ollama-compatible</option>
                      <option value="openai_compatible">OpenAI-compatible API</option>
                      <option value="codex">Codex (ChatGPT subscription)</option>
                    </select>
                  </label>
                  <label>
                    Model
                    {selectedProvider === "codex" ? <CodexModelPicker name="model" value={model} onChange={setModel} /> : <>
                    <span className="input-action">
                      {models.length > 0 && !manualModel ? (
                        <select
                          name="model"
                          value={model}
                          onChange={(event) => {
                            if (event.target.value === MANUAL_MODEL_OPTION) setManualModel(true);
                            else setModel(event.target.value);
                          }}
                        >
                          <option value="">Select a detected model</option>
                          {model && !models.some((item) => item.id === model) && <option value={model}>{model} (current selection)</option>}
                          {models.map((item) => (
                            <option key={item.id} value={item.id}>
                              {item.id}{item.supports_tools === false ? " (no tool support)" : ""}
                            </option>
                          ))}
                          <option value={MANUAL_MODEL_OPTION}>Enter a model name manually…</option>
                        </select>
                      ) : (
                        <input {...nonCredentialInput} name="model" value={model} onChange={(event) => setModel(event.target.value)} placeholder="e.g. llama3.2:3b" />
                      )}
                      <button type="button" className="secondary" onClick={() => void discoverModels()} disabled={actions["ai-models"]?.phase === "pending"}>
                        <RefreshCw size={14} /> Refresh
                      </button>
                    </span>
                    {models.length > 0 && manualModel && (
                      <button type="button" className="link-button" onClick={() => setManualModel(false)}>Choose from {models.length} detected model{models.length === 1 ? "" : "s"}</button>
                    )}</>}
                  </label>
                </div>
                {selectedProvider === "codex" ? <><input {...nonCredentialInput} type="hidden" name="endpoint" value="" /></> : <div className="field-grid">
                  <label>
                    Endpoint
                    <input {...nonCredentialInput} name="endpoint" type="url" defaultValue={config.endpoint} placeholder="http://host.docker.internal:11434" />
                    <small>ServerSense adds /v1/chat/completions when sending requests.</small>
                  </label>
                  <div className="credential-field">
                    <label>
                      API key
                      <input {...nonCredentialInput} name="api_key" type="password" placeholder={config.api_key_configured ? "Configured — leave blank to keep" : "Optional for local endpoints"} />
                    </label>
                    {config.api_key_configured && (
                      <button type="button" className="secondary" onClick={() => void clearApiKey()} disabled={actions["ai-key-clear"]?.phase === "pending"}>
                        {actions["ai-key-clear"]?.phase === "pending" ? <LoaderCircle className="spin" size={16} /> : <Trash2 size={16} />}
                        {actions["ai-key-clear"]?.phase === "pending" ? "Clearing…" : "Clear saved key"}
                      </button>
                    )}
                  </div>
                </div>
                }
                <ActionFeedback status={actions["ai-models"]} />
              </section>

              <section id="ai-fallback" className="settings-form-section">
                <div className="settings-section-heading">
                  <div><span>02</span><h3>Fallback model</h3></div>
                  <p>Try this model once if the primary provider is unavailable, rate limited, or out of allowance. Both attempts share the maximum job runtime and response limits. Save before testing.</p>
                </div>
                <div className="field-grid">
                  <label>Fallback provider<select name="fallback_provider" value={fallbackProvider} onChange={(event) => setFallbackProvider(event.target.value)}>
                    <option value="disabled">No fallback</option><option value="ollama">Ollama-compatible</option><option value="openai_compatible">OpenAI-compatible API</option><option value="codex">Codex (ChatGPT subscription)</option>
                  </select></label>
                  <label>Fallback model{fallbackProvider === "codex" ? <CodexModelPicker name="fallback_model" value={fallbackModel} onChange={setFallbackModel} /> : <input {...nonCredentialInput} name="fallback_model" value={fallbackModel} onChange={(event) => setFallbackModel(event.target.value)} placeholder="e.g. llama3.2:3b" />}</label>
                  <label>Fallback endpoint<input {...nonCredentialInput} name="fallback_endpoint" type="url" defaultValue={config.fallback_endpoint ?? ""} placeholder="http://host.docker.internal:11434" /><small>Required for Ollama and OpenAI-compatible providers.</small></label>
                  <div className="credential-field">
                    <label>Fallback API key<input {...nonCredentialInput} name="fallback_api_key" type="password" placeholder={config.fallback_api_key_configured ? "Configured - leave blank to keep" : "Optional for local endpoints"} /></label>
                    {config.fallback_api_key_configured && <button type="button" className="secondary" onClick={() => void runAction("fallback-clear", "Clearing fallback key...", async () => { const updated = await api<AIConfig>("/api/settings/ai/fallback/api-key", { method: "DELETE" }); setConfig(updated); return updated; }, "Fallback key cleared.")}>Clear saved fallback key</button>}
                  </div>
                </div>
                <div className="settings-control-grid">
                  <label>Fallback context window<input {...nonCredentialInput} name="fallback_context_window" type="number" min="1024" max="262144" defaultValue={config.fallback_context_window ?? 4096} /></label>
                  <label>Fallback temperature<input {...nonCredentialInput} name="fallback_temperature" type="number" min="0" max="2" step="0.1" defaultValue={config.fallback_temperature ?? 0.2} /></label>
                  <label>Fallback inactivity timeout (seconds)<input {...nonCredentialInput} name="fallback_timeout_seconds" type="number" min="5" max="600" defaultValue={config.fallback_timeout_seconds ?? 120} /></label>
                  <label>Fallback tool compatibility<select name="fallback_tool_calling" defaultValue={config.fallback_tool_calling ?? "auto"}><option value="auto">Auto compatibility</option><option value="native">Require native tools</option><option value="curated_context">Curated context only</option></select></label>
                </div>
                <button type="button" className="secondary" disabled={actions["fallback-test"]?.phase === "pending"} onClick={() => void runAction("fallback-test", "Testing fallback...", () => api<{ detail: string }>("/api/settings/ai/test?target=fallback", { method: "POST" }), (result) => result.detail)}>Test fallback connection</button>
                <ActionFeedback status={actions["fallback-test"]} /><ActionFeedback status={actions["fallback-clear"]} />
              </section>
              {(selectedProvider === "codex" || fallbackProvider === "codex") && <CodexSettings />}

              <section id="ai-behavior" className="settings-form-section">
                <div className="settings-section-heading">
                  <div><span>03</span><h3>Generation behavior</h3></div>
                  <p>Control response size, model behavior, and provider timeouts.</p>
                </div>
                <div className="settings-control-grid">
                  <label>Context window<input {...nonCredentialInput} name="context_window" type="number" min="1024" defaultValue={config.context_window} /><small>Total token capacity used to budget SENSE instructions, context, tools, and the response.</small></label>
                  <label>Temperature<input {...nonCredentialInput} name="temperature" type="number" min="0" max="2" step="0.1" defaultValue={config.temperature} /></label>
                  <label>Codex reasoning<select {...nonCredentialInput} name="codex_reasoning_effort" defaultValue={config.codex_reasoning_effort ?? "medium"}><option value="low">Low</option><option value="medium">Medium</option><option value="high">High</option></select><small>Higher effort allows deeper investigation but can take longer and use more allowance. Tool calls and runtime remain bounded.</small></label>
                  <label>Fallback Codex reasoning<select {...nonCredentialInput} name="fallback_codex_reasoning_effort" defaultValue={config.fallback_codex_reasoning_effort ?? "medium"}><option value="low">Low</option><option value="medium">Medium</option><option value="high">High</option></select><small>Used when the fallback provider is Codex. Background summaries use low effort.</small></label>
                  <label>Maximum tool calls<input {...nonCredentialInput} name="max_tool_calls" type="number" min="1" max="12" defaultValue={config.max_tool_calls} /></label>
                  <label>Provider inactivity timeout (seconds)<input {...nonCredentialInput} name="timeout_seconds" type="number" min="5" max="600" defaultValue={config.timeout_seconds} /><small>Maximum wait for response data. This can stop a stalled request before the overall job runtime limit.</small></label>
                  <label>Maximum response tokens<input {...nonCredentialInput} name="max_output_tokens" type="number" min="64" max="4096" defaultValue={config.max_output_tokens} /><small>Generation space reserved within the context window.</small></label>
                  <label>Tool compatibility<select name="tool_calling" defaultValue={config.tool_calling}><option value="auto">Auto fallback</option><option value="native">Require native tools</option><option value="curated_context">Curated context only</option></select></label>
                </div>
              </section>

              <section id="ai-limits" className="settings-form-section">
                <div className="settings-section-heading">
                  <div><span>04</span><h3>Jobs, context, and retention</h3></div>
                  <p>Set hard resource boundaries for model work.</p>
                </div>
                <div className="settings-control-grid">
                  <label>Background after (seconds)<input {...nonCredentialInput} name="background_threshold_seconds" type="number" min="5" max="600" defaultValue={config.background_threshold_seconds} /><small>Changes presentation only; processing continues.</small></label>
                  <label>Maximum runtime (seconds)<input {...nonCredentialInput} name="max_runtime_seconds" type="number" min="30" max="3600" defaultValue={config.max_runtime_seconds} /><small>Overall wall-clock limit. Provider inactivity and connection limits can stop a request sooner.</small></label>
                  <label>Concurrent AI jobs<input {...nonCredentialInput} name="max_concurrent_jobs" type="number" min="1" max="4" defaultValue={config.max_concurrent_jobs} /></label>
                  <label>Maximum queued jobs<input {...nonCredentialInput} name="max_queued_jobs" type="number" min="1" max="100" defaultValue={config.max_queued_jobs} /></label>
                  <label>Conversation retention (days)<input {...nonCredentialInput} name="conversation_retention_days" type="number" min="1" max="365" defaultValue={config.conversation_retention_days} /></label>
                  <label>Maximum AI context (characters)<input {...nonCredentialInput} name="max_context_chars" type="number" min="12000" max="200000" step="1000" defaultValue={config.max_context_chars} /><small>Secondary safety cap; SENSE applies whichever prompt limit is lower.</small></label>
                  <label>Maximum telemetry (characters)<input {...nonCredentialInput} name="max_telemetry_chars" type="number" min="2000" max="100000" step="1000" defaultValue={config.max_telemetry_chars} /></label>
                </div>
              </section>

              <section id="ai-automation" className="settings-form-section">
                <div className="settings-section-heading">
                  <div><span>05</span><h3>Automation and notifications</h3></div>
                  <p>These optional features run separately from deterministic monitoring.</p>
                </div>
                <div className="settings-toggle-grid">
                  <label className="check"><input {...nonCredentialInput} name="notify_long_running_jobs" type="checkbox" defaultChecked={config.notify_long_running_jobs} /><span><b>Long-running job notifications</b><small>Use notifications by default when a long SENSE request finishes.</small></span></label>
                  <label className="check"><input {...nonCredentialInput} name="browser_notifications" type="checkbox" defaultChecked={config.browser_notifications} /><span><b>Browser notifications</b><small>Allow eligible completed jobs to show a system notification.</small></span></label>
                  <label className="check"><input {...nonCredentialInput} name="proactive_insights" type="checkbox" defaultChecked={config.proactive_insights} /><span><b>Explain new alerts with SENSE</b><small>Request a model explanation after deterministic alerts are safely recorded.</small></span></label>
                  <label className="check"><input {...nonCredentialInput} name="dashboard_summaries" type="checkbox" defaultChecked={config.dashboard_summaries} /><span><b>Add a cached AI dashboard summary</b><small>First attempt occurs within about five minutes. It needs a configured model and one storage sample; a forecast may still be learning.</small></span></label>
                </div>
                <div className="summary-timing-note">
                  <RefreshCw size={16} />
                  <p><b>Summary timing</b><span>Refreshes every six hours, or after new alert/media activity once the prior summary is at least 15 minutes old. Cached summaries are shown for up to 12 hours. Use Refresh on the dashboard to bypass the schedule or retry cooldown. Interactive SENSE requests take priority.</span></p>
                </div>
              </section>
              <div className="permission-box">
                <CheckCircle2 />
                <div>
                  <b>Read-only policy enforced</b>
                  <p>
                    SENSE can query ServerSense’s allowlisted telemetry tools.
                    It cannot execute shell commands, change Docker, delete
                    files, or modify Unraid.
                  </p>
                </div>
              </div>
              <div className="form-feedback">
                <ActionFeedback status={actions["ai-test"]} />
                <ActionFeedback status={actions["ai-save"]} />
                <ActionFeedback status={actions["ai-key-clear"]} />
              </div>
              <div className="form-actions">
                <button
                  type="button"
                  className="secondary"
                  onClick={test}
                  disabled={actions["ai-test"]?.phase === "pending"}
                >
                  {actions["ai-test"]?.phase === "pending" && (
                    <LoaderCircle className="spin" size={16} />
                  )}
                  {actions["ai-test"]?.phase === "pending"
                    ? "Testing model…"
                    : "Test model"}
                </button>
                <button
                  className="primary"
                  disabled={actions["ai-save"]?.phase === "pending"}
                >
                  {actions["ai-save"]?.phase === "pending" ? (
                    <LoaderCircle className="spin" size={16} />
                  ) : (
                    <Save size={16} />
                  )}
                  {actions["ai-save"]?.phase === "pending"
                    ? "Saving…"
                    : "Save AI settings"}
                </button>
              </div>
            </form>
          </Card>
          <Card className="settings-card" hidden={activeSection !== "alerts"} aria-label="Alert settings">
            <span id="alerts" />
            <div className="settings-title">
              <span>
                <Bell />
              </span>
              <div>
                <h2>Alert thresholds</h2>
                <p>
                  Choose when alerts are created and which ones are sent to your
                  notification providers.
                </p>
              </div>
            </div>
            <form {...nonCredentialInput} onSubmit={saveAlerts}>
              <div className="field-grid three">
                <label>
                  Free storage threshold (%)
                  <input {...nonCredentialInput}
                    name="free_percent_threshold"
                    type="number"
                    min="1"
                    max="50"
                    defaultValue={alerts.free_percent_threshold}
                  />
                </label>
                <label>
                  Notify before projected exhaustion (days)
                  <input {...nonCredentialInput}
                    name="forecast_days_threshold"
                    type="number"
                    min="1"
                    max="3650"
                    defaultValue={alerts.forecast_days_threshold}
                  />
                </label>
                <label>
                  Disk temperature (°C)
                  <input {...nonCredentialInput}
                    name="temperature_c_threshold"
                    type="number"
                    min="30"
                    max="90"
                    defaultValue={alerts.temperature_c_threshold}
                  />
                </label>
              </div>
              <div className="notification-preferences">
                <p>
                  <b>Notification categories</b>
                  <br />
                  Monitoring alerts are always recorded. Uncheck a category to keep
                  it out of webhook, Discord, Pushover, and email delivery.
                </p>
                <div className="field-grid">
                  <label className="check">
                    <input {...nonCredentialInput}
                      name="notify_storage_low"
                      type="checkbox"
                      defaultChecked={alerts.notify_storage_low}
                    />
                    <span>Low free storage</span>
                  </label>
                  <label className="check">
                    <input {...nonCredentialInput}
                      name="notify_forecast_low"
                      type="checkbox"
                      defaultChecked={alerts.notify_forecast_low}
                    />
                    <span>Projected storage exhaustion</span>
                  </label>
                  <label className="check">
                    <input {...nonCredentialInput}
                      name="notify_disk_smart"
                      type="checkbox"
                      defaultChecked={alerts.notify_disk_smart}
                    />
                    <span>SMART warnings and failures</span>
                  </label>
                  <label className="check">
                    <input {...nonCredentialInput}
                      name="notify_disk_temperature"
                      type="checkbox"
                      defaultChecked={alerts.notify_disk_temperature}
                    />
                    <span>High disk temperature</span>
                  </label>
                  <label className="check">
                    <input {...nonCredentialInput}
                      name="notify_container_stopped"
                      type="checkbox"
                      defaultChecked={alerts.notify_container_stopped}
                    />
                    <span>Containers stopped over 10 minutes</span>
                  </label>
                  <label className="check">
                    <input {...nonCredentialInput}
                      name="notify_sense_jobs"
                      type="checkbox"
                      defaultChecked={alerts.notify_sense_jobs}
                    />
                    <span>Long-running SENSE job results</span>
                  </label>
                </div>
              </div>
              <ActionFeedback status={actions["alerts-save"]} />
              <div className="form-actions">
                <button
                  className="primary"
                  disabled={actions["alerts-save"]?.phase === "pending"}
                >
                  {actions["alerts-save"]?.phase === "pending" ? (
                    <LoaderCircle className="spin" size={16} />
                  ) : (
                    <Save size={16} />
                  )}
                  {actions["alerts-save"]?.phase === "pending"
                    ? "Saving…"
                    : "Save alert preferences"}
                </button>
              </div>
            </form>
          </Card>
          <Card className="settings-card" hidden={activeSection !== "monitoring"} aria-label="General settings">
            <span id="monitoring" />
            <div className="settings-title">
              <span>
                <SlidersHorizontal />
              </span>
              <div>
                <h2>General &amp; monitoring</h2>
                <p>Review the collection mode selected during first-launch setup.</p>
              </div>
            </div>
            <div className="settings-summary">
              <div>
                <small>SERVER</small>
                <b>{general.server_name || "ServerSense Host"}</b>
              </div>
              <div>
                <small>COLLECTION MODE</small>
                <b>{general.demo_mode ? "Demo data" : "Live monitoring"}</b>
              </div>
              <div>
                <small>TIMEZONE</small>
                <b>{general.timezone}</b>
              </div>
            </div>
            {general.timezone_warning && (
              <div className="form-error">{general.timezone_warning}</div>
            )}
            {general.timezone_configurable ? (
              <form {...nonCredentialInput} onSubmit={saveTimezone}>
                <label>
                  Display timezone
                  <input {...nonCredentialInput}
                    name="timezone"
                    defaultValue={general.timezone}
                    placeholder="America/Chicago"
                    required
                  />
                  <small>
                    Use an IANA timezone name. This fallback is available because the
                    container TZ variable is not set.
                  </small>
                </label>
                <ActionFeedback status={actions["timezone-save"]} />
                <div className="form-actions">
                  <button
                    className="primary"
                    disabled={actions["timezone-save"]?.phase === "pending"}
                  >
                    <Save size={16} />
                    Save timezone
                  </button>
                </div>
              </form>
            ) : (
              <p className="settings-note">
                Display timezone is controlled by the container <code>TZ</code> variable.
              </p>
            )}
            <div className="permission-box">
              <CheckCircle2 />
              <div>
                <b>Monitoring is independent of SENSE AI</b>
                <p>
                  Collection, forecasts, and deterministic alerts continue when
                  the AI provider is disabled or unavailable.
                </p>
              </div>
            </div>
            <p className="settings-note">
              Monitoring mode is locked after setup so demo and live telemetry
              cannot be mixed in the same database.
            </p>
          </Card>
          <Card className="settings-card" hidden={activeSection !== "notifications"} aria-label="Notification settings">
            <span id="notifications" />
            <div className="settings-title">
              <span>
                <Plug />
              </span>
              <div>
                <h2>Notification delivery</h2>
                <p>Choose where alerts and SENSE job results are delivered. Save provider details before testing.</p>
              </div>
            </div>
            <form {...nonCredentialInput} onSubmit={saveWebhook}>
              <div className="notification-option">
                <label className="check">
                  <input {...nonCredentialInput}
                    name="webhook_enabled"
                    type="checkbox"
                    defaultChecked={alerts.webhook_enabled}
                  />
                  <span>
                    <b>Generic webhook</b>
                    <small>Send each alert as structured JSON.</small>
                  </span>
                </label>
                <label>
                  Webhook URL
                  <input {...nonCredentialInput}
                    name="webhook_url"
                    type="url"
                    placeholder={secretPlaceholder(
                      alerts.webhook_configured,
                      "https://example.com/webhook",
                    )}
                  />
                </label>
                <TestNotificationButton
                  label="webhook"
                  status={actions["notification-test-webhook"]}
                  onTest={testNotification}
                />
              </div>
              <div className="notification-option">
                <label className="check">
                  <input {...nonCredentialInput}
                    name="discord_enabled"
                    type="checkbox"
                    defaultChecked={alerts.discord_enabled}
                  />
                  <span>
                    <b>Discord</b>
                    <small>Post a formatted alert embed to a Discord channel.</small>
                  </span>
                </label>
                <label>
                  Discord webhook URL
                  <input {...nonCredentialInput}
                    name="discord_webhook_url"
                    type="url"
                    placeholder={secretPlaceholder(
                      alerts.discord_webhook_url_configured,
                      "https://discord.com/api/webhooks/…",
                    )}
                  />
                </label>
                <TestNotificationButton
                  label="discord"
                  status={actions["notification-test-discord"]}
                  onTest={testNotification}
                />
              </div>
              <div className="notification-option">
                <label className="check">
                  <input {...nonCredentialInput}
                    name="pushover_enabled"
                    type="checkbox"
                    defaultChecked={alerts.pushover_enabled}
                  />
                  <span>
                    <b>Pushover</b>
                    <small>Send alerts through your Pushover application.</small>
                  </span>
                </label>
                <div className="field-grid">
                  <label>
                    User key
                    <input {...nonCredentialInput}
                      name="pushover_user_key"
                      type="password"

                      placeholder={secretPlaceholder(
                        alerts.pushover_user_key_configured,
                        "Pushover user key",
                      )}
                    />
                  </label>
                  <label>
                    Application token
                    <input {...nonCredentialInput}
                      name="pushover_app_token"
                      type="password"

                      placeholder={secretPlaceholder(
                        alerts.pushover_app_token_configured,
                        "Application API token",
                      )}
                    />
                  </label>
                </div>
                <TestNotificationButton
                  label="pushover"
                  status={actions["notification-test-pushover"]}
                  onTest={testNotification}
                />
              </div>
              <div className="notification-option">
                <label className="check">
                  <input {...nonCredentialInput}
                    name="email_enabled"
                    type="checkbox"
                    defaultChecked={alerts.email_enabled}
                  />
                  <span>
                    <b>Email</b>
                    <small>Deliver alert messages through an SMTP server.</small>
                  </span>
                </label>
                <div className="field-grid three">
                  <label>
                    SMTP host
                    <input {...nonCredentialInput} name="smtp_host" defaultValue={alerts.smtp_host} />
                  </label>
                  <label>
                    Port
                    <input {...nonCredentialInput}
                      name="smtp_port"
                      type="number"
                      min="1"
                      max="65535"
                      defaultValue={alerts.smtp_port}
                    />
                  </label>
                  <label>
                    Security
                    <select name="smtp_security" defaultValue={alerts.smtp_security}>
                      <option value="starttls">STARTTLS</option>
                      <option value="tls">TLS / SSL</option>
                      <option value="none">None</option>
                    </select>
                  </label>
                </div>
                <div className="field-grid">
                  <label>
                    SMTP username
                    <input {...nonCredentialInput}
                      name="smtp_username"
                      placeholder={secretPlaceholder(
                        alerts.smtp_username_configured,
                        "Optional username",
                      )}

                    />
                  </label>
                  <label>
                    SMTP password
                    <input {...nonCredentialInput}
                      name="smtp_password"
                      type="password"
                      placeholder={secretPlaceholder(
                        alerts.smtp_password_configured,
                        "Optional password",
                      )}

                    />
                  </label>
                </div>
                <div className="field-grid">
                  <label>
                    From address
                    <input {...nonCredentialInput}
                      name="email_from"
                      type="email"
                      defaultValue={alerts.email_from}
                    />
                  </label>
                  <label>
                    To address
                    <input {...nonCredentialInput}
                      name="email_to"
                      type="email"
                      defaultValue={alerts.email_to}
                    />
                  </label>
                </div>
                <TestNotificationButton
                  label="email"
                  status={actions["notification-test-email"]}
                  onTest={testNotification}
                />
              </div>
              <ActionFeedback status={actions["integrations-save"]} />
              <div className="form-actions">
                <button
                  className="primary"
                  disabled={actions["integrations-save"]?.phase === "pending"}
                >
                  {actions["integrations-save"]?.phase === "pending" ? (
                    <LoaderCircle className="spin" size={16} />
                  ) : (
                    <Save size={16} />
                  )}
                  {actions["integrations-save"]?.phase === "pending"
                    ? "Saving…"
                    : "Save notification providers"}
                </button>
              </div>
            </form>
          </Card>
          <Card className="settings-card" hidden={activeSection !== "integrations"} aria-label="Media integration settings">
            <span id="integrations" />
            <div className="media-integrations">
              <div className="settings-title">
                <span>
                  <Bot />
                </span>
                <div>
                  <h2>Media integrations</h2>
                  <p>
                    Add any number of named Sonarr or Radarr instances. SENSE uses
                    their normalized, read-only history only while AI is enabled.
                  </p>
                </div>
              </div>
              {integrations.configured.map((item) => (
                <form {...nonCredentialInput}
                  className="media-integration-editor"
                  key={item.id}
                  onSubmit={(event) => void saveMediaIntegration(event, item.id)}
                >
                  <div className="field-grid three">
                    <label>
                      Type
                      <input {...nonCredentialInput} type="hidden" name="provider" value={item.provider} />
                      <select value={item.provider} disabled>
                        <option value="sonarr">Sonarr</option>
                        <option value="radarr">Radarr</option>
                      </select>
                    </label>
                    <label>
                      Instance name
                      <input {...nonCredentialInput} name="name" defaultValue={item.name} required />
                    </label>
                    <label>
                      URL
                      <input {...nonCredentialInput} name="url" type="url" defaultValue={item.url} required />
                    </label>
                  </div>
                  <div className="field-grid">
                    <label>
                      API key
                      <input {...nonCredentialInput}
                        name="api_key"
                        type="password"

                        placeholder={secretPlaceholder(
                          item.api_key_configured,
                          "Sonarr or Radarr API key",
                        )}
                      />
                    </label>
                    <label className="check media-enabled">
                      <input {...nonCredentialInput} name="enabled" type="checkbox" defaultChecked={item.enabled} />
                      <span>Collect AI context</span>
                    </label>
                  </div>
                  <ActionFeedback status={actions[`media-save-${item.id}`]} />
                  <p className="muted">
                    Media inventory: {item.inventory_captured_at
                      ? `${item.inventory_file_count ?? 0} files · Last complete snapshot ${formatDateTime(item.inventory_captured_at, timeZone)}`
                      : "Waiting for the first complete snapshot"}.
                    {item.inventory_status === "collection_failed" && " Latest collection failed; the previous snapshot is preserved. Collection retries automatically."}
                    {" Snapshots run hourly while AI context collection is enabled. The first snapshot establishes a baseline."}
                  </p>
                  <ActionFeedback status={actions[`media-test-${item.id}`]} />
                  <ActionFeedback status={actions[`media-delete-${item.id}`]} />
                  <div className="form-actions media-actions">
                    <button
                      className="primary"
                      disabled={actions[`media-save-${item.id}`]?.phase === "pending"}
                    >
                      {actions[`media-save-${item.id}`]?.phase === "pending" ? (
                        <LoaderCircle className="spin" size={16} />
                      ) : (
                        <Save size={16} />
                      )}
                      Save {item.name}
                    </button>
                    <button
                      className="secondary"
                      type="button"
                      onClick={() => void testMediaIntegration(item.id)}
                      disabled={actions[`media-test-${item.id}`]?.phase === "pending"}
                    >
                      Test connection
                    </button>
                    <button
                      className="secondary danger"
                      type="button"
                      onClick={() => void deleteMediaIntegration(item.id, item.name)}
                      disabled={actions[`media-delete-${item.id}`]?.phase === "pending"}
                    >
                      <Trash2 size={16} /> Remove
                    </button>
                  </div>
                </form>
              ))}
              <form {...nonCredentialInput}
                className="media-integration-editor add"
                onSubmit={(event) => void saveMediaIntegration(event)}
              >
                <h4>ADD MEDIA MANAGER</h4>
                <div className="field-grid three">
                  <label>
                    Type
                    <select name="provider" defaultValue="radarr">
                      <option value="sonarr">Sonarr</option>
                      <option value="radarr">Radarr</option>
                    </select>
                  </label>
                  <label>
                    Instance name
                    <input {...nonCredentialInput} name="name" placeholder="Movies or Anime" required />
                  </label>
                  <label>
                    URL
                    <input {...nonCredentialInput} name="url" type="url" placeholder="http://radarr:7878" required />
                  </label>
                </div>
                <div className="field-grid">
                  <label>
                    API key
                    <input {...nonCredentialInput} name="api_key" type="password" required />
                  </label>
                  <label className="check media-enabled">
                    <input {...nonCredentialInput} name="enabled" type="checkbox" defaultChecked />
                    <span>Collect AI context</span>
                  </label>
                </div>
                <ActionFeedback status={actions["media-add"]} />
                <div className="form-actions">
                  <button
                    className="primary"
                    disabled={actions["media-add"]?.phase === "pending"}
                  >
                    {actions["media-add"]?.phase === "pending" ? (
                      <LoaderCircle className="spin" size={16} />
                    ) : (
                      <Plus size={16} />
                    )}
                    Add instance
                  </button>
                </div>
              </form>
            </div>
          </Card>
          <Card className="settings-card" hidden={activeSection !== "advanced"} aria-label="Maintenance settings">
            <span id="advanced" />
            <div className="settings-title">
              <span>
                <Database />
              </span>
              <div>
                <h2>Maintenance &amp; diagnostics</h2>
                <p>
                  Create a consistent SQLite backup or download a sanitized
                  diagnostic bundle.
                </p>
              </div>
            </div>
            <div className="advanced-actions">
              <div className="advanced-action">
                <button
                  className="secondary"
                  onClick={createBackup}
                  disabled={actions.backup?.phase === "pending"}
                >
                  {actions.backup?.phase === "pending" ? (
                    <LoaderCircle className="spin" size={16} />
                  ) : (
                    <Database size={16} />
                  )}
                  {actions.backup?.phase === "pending"
                    ? "Creating backup…"
                    : "Create backup"}
                </button>
                <ActionFeedback status={actions.backup} />
              </div>
              <a className="secondary" href="/api/system/diagnostics">
                <Download size={16} />
                Download diagnostics
              </a>
            </div>
          </Card>
        </div>
      </div>
    </div>
  );
}
