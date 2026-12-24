import { nonCredentialInput } from "../autofill";
import { FormEvent, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  Bell,
  Bot,
  CheckCircle2,
  Database,
  Folder,
  Download,
  LoaderCircle,
  Plus,
  Plug,
  Save,
  ShieldCheck,
  SlidersHorizontal,
  Trash2,
} from "lucide-react";
import { api } from "../api";
import { Card, PageHeader } from "../components/UI";
import SecuritySettings from "../components/SecuritySettings";
import SenseAISettings from "../components/SenseAISettings";
import StorageScanSettings from "../components/StorageScanSettings";
import { ActionFeedback, type ActionStatus } from "../components/ActionFeedback";
import { useActionStatus } from "../components/useActionStatus";
import type { AIConfig, ShareUsageConfig } from "../types";
import { useTimeZone } from "../timeZoneContext";
import { formatDateTime } from "../timeFormat";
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
  notify_ai_errors: boolean;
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
type LibraryRoot = {
  id?: string;
  name: string;
  path: string;
  kind: "movie" | "tv";
};
type LibraryConfig = {
  roots: LibraryRoot[];
  scan_status: string;
  scan_captured_at?: string | null;
  title_count?: number | null;
  file_count?: number | null;
  library_display?: string | null;
};
type DirectoryListing = {
  path: string | null;
  parent: string | null;
  selectable: boolean;
  directories: Array<{ name: string; path: string }>;
  truncated: boolean;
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
    username?: string;
    min_seed_days?: number;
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
  notify_ai_errors: alerts.notify_ai_errors,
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
const SECRET_LABELS: Record<string, string> = {
  sonarr: "Sonarr or Radarr API key",
  radarr: "Sonarr or Radarr API key",
  qbittorrent: "qBittorrent password",
  plex: "Plex token",
};
const URL_EXAMPLES: Record<string, string> = {
  sonarr: "http://sonarr:8989",
  radarr: "http://radarr:7878",
  qbittorrent: "http://qbittorrent:8080",
  plex: "http://plex:32400",
};
const isMediaManager = (provider: string) => provider === "sonarr" || provider === "radarr";

function ConnectionFields({
  provider,
  username,
  minSeedDays,
  placeholder,
  required = false,
}: {
  provider: string;
  username?: string;
  minSeedDays?: number;
  placeholder?: string;
  required?: boolean;
}) {
  if (provider !== "qbittorrent") {
    return (
      <label>
        {provider === "plex" ? "Plex token" : "API key"}
        <input {...nonCredentialInput} name="api_key" type="password" placeholder={placeholder} required={required} />
      </label>
    );
  }
  return (
    <>
      <label>
        qBittorrent username
        <input {...nonCredentialInput} name="username" defaultValue={username} maxLength={160} />
      </label>
      <label>
        qBittorrent password
        <input {...nonCredentialInput} name="api_key" type="password" placeholder={placeholder} />
      </label>
      <label>
        Minimum seed time (days)
        <input {...nonCredentialInput} name="min_seed_days" type="number" min="0" max="3650" step="1" defaultValue={minSeedDays ?? 30} required />
      </label>
    </>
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
  { id: "ai", label: "SENSE AI", description: "Models & features", icon: <Bot /> },
  { id: "alerts", label: "Alerts", description: "Thresholds & categories", icon: <Bell /> },
  { id: "notifications", label: "Notifications", description: "Delivery providers", icon: <Bell /> },
  { id: "integrations", label: "Integrations", description: "Media & storage scans", icon: <Plug /> },
  { id: "advanced", label: "Maintenance", description: "Backups & diagnostics", icon: <Database /> },
];
const sectionFromHash = () => {
  const hash = window.location.hash.slice(1);
  const id = hash.startsWith("ai-") ? "ai" : hash;
  return settingsSections.some((section) => section.id === id) ? id : "monitoring";
};

export default function SettingsPage() {
  const { timeZone, setTimeZone } = useTimeZone();
  const [config, setConfig] = useState<AIConfig>();
  const [alerts, setAlerts] = useState<AlertConfig>();
  const [general, setGeneral] = useState<GeneralConfig>();
  const [integrations, setIntegrations] = useState<IntegrationsConfig>();
  const [newProvider, setNewProvider] = useState("radarr");
  const [libraries, setLibraries] = useState<LibraryConfig>();
  const [libraryDraft, setLibraryDraft] = useState<LibraryRoot[]>([]);
  const [shareUsage, setShareUsage] = useState<ShareUsageConfig>();
  const [pickerIndex, setPickerIndex] = useState<number | null>(null);
  const [picker, setPicker] = useState<DirectoryListing>();
  const [pickerError, setPickerError] = useState("");
  const [pickerLoading, setPickerLoading] = useState(false);
  const pickerRequestRef = useRef(0);
  const pickerPanelRef = useRef<HTMLDivElement>(null);
  const { actions, runAction } = useActionStatus();
  const [loadState, setLoadState] = useState<"loading" | "ready" | "error">("loading");
  const [loadError, setLoadError] = useState("");
  const [activeSection, setActiveSection] = useState(sectionFromHash);

  const [loadAttempt, setLoadAttempt] = useState(0);
  const loadSettings = () => {
    setLoadState("loading");
    setLoadError("");
    setLoadAttempt((current) => current + 1);
  };

  // State changes only after the requests settle; the initial render is already "loading".
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const [ai, alertConfig, generalConfig, integrationsConfig, libraryConfig, shareUsageConfig] = await Promise.all([
          api<AIConfig>("/api/settings/ai"),
          api<AlertConfig>("/api/settings/alerts"),
          api<GeneralConfig>("/api/settings/general"),
          api<IntegrationsConfig>("/api/integrations"),
          api<LibraryConfig>("/api/settings/media-libraries"),
          api<ShareUsageConfig>("/api/settings/share-usage"),
        ]);
        if (cancelled) return;
        setConfig(ai);
        setAlerts(alertConfig);
        setGeneral(generalConfig);
        setIntegrations(integrationsConfig);
        setLibraries(libraryConfig);
        setLibraryDraft(libraryConfig.roots ?? []);
        setShareUsage(shareUsageConfig);
        setLoadState("ready");
      } catch (error) {
        if (cancelled) return;
        setLoadError(error instanceof Error ? error.message : "Settings could not be loaded.");
        setLoadState("error");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [loadAttempt]);

  useEffect(() => {
    const updateSection = () => setActiveSection(sectionFromHash());
    window.addEventListener("hashchange", updateSection);
    return () => window.removeEventListener("hashchange", updateSection);
  }, []);

  useEffect(() => {
    if (pickerIndex === null) return;
    pickerPanelRef.current?.scrollIntoView?.({ block: "nearest" });
    pickerPanelRef.current?.focus();
  }, [pickerIndex, picker, pickerError]);

  if (loadState !== "ready" || !config || !alerts || !general || !integrations || !libraries || !shareUsage) {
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
                <button type="button" className="secondary" onClick={loadSettings}>
                  Try again
                </button>
              </div>
            </>
          )}
        </Card>
      </div>
    );
  }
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
            notify_ai_errors: form.get("notify_ai_errors") === "on",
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
  const closeLibraryPicker = () => {
    pickerRequestRef.current += 1;
    setPickerIndex(null);
    setPicker(undefined);
    setPickerError("");
    setPickerLoading(false);
  };
  const openLibraryPicker = async (index: number, path?: string) => {
    const request = ++pickerRequestRef.current;
    setPickerIndex(index);
    setPickerError("");
    setPickerLoading(true);
    try {
      const query = path ? `?path=${encodeURIComponent(path)}` : "";
      const listing = await api<DirectoryListing>(`/api/settings/media-libraries/directories${query}`);
      if (request !== pickerRequestRef.current) return;
      setPicker(listing);
    } catch (error) {
      if (request !== pickerRequestRef.current) return;
      setPicker(undefined);
      setPickerError(error instanceof Error ? error.message : "Folders could not be listed.");
    } finally {
      if (request === pickerRequestRef.current) setPickerLoading(false);
    }
  };
  const saveMediaLibraries = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    await runAction(
      "library-save",
      "Saving library folders…",
      async () => {
        const saved = await api<LibraryConfig>("/api/settings/media-libraries", {
          method: "PUT",
          body: JSON.stringify({
            roots: libraryDraft.map((root) => ({
              id: root.id,
              name: root.name,
              path: root.path,
              kind: root.kind,
            })),
          }),
        });
        setLibraries(saved);
        setLibraryDraft(saved.roots);
        return saved;
      },
      "Library folders saved.",
    );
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
      integrationId ? "Saving integration…" : "Adding integration…",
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
              ...(form.get("provider") === "qbittorrent" && {
                username: form.get("username") || null,
                min_seed_days: Number(form.get("min_seed_days") ?? 30),
              }),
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
      integrationId ? "Integration saved." : "Integration added.",
    );
  };
  const testMediaIntegration = async (integrationId: number) => {
    await runAction(
      `media-test-${integrationId}`,
      "Testing connection…",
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
      "Removing integration…",
      async () => {
        await api(`/api/integrations/${integrationId}`, { method: "DELETE" });
        await refreshIntegrations();
      },
      "Integration removed.",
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
          <SenseAISettings config={config} onConfigChange={setConfig} hidden={activeSection !== "ai"} />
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
                  <label className="check">
                    <input {...nonCredentialInput}
                      name="notify_ai_errors"
                      type="checkbox"
                      defaultChecked={alerts.notify_ai_errors}
                    />
                    <span>AI errors</span>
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
                    Add qBittorrent to see which downloads can be removed, and Plex to
                    protect every file it plays. ServerSense never deletes anything itself.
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
                        <option value="qbittorrent">qBittorrent</option>
                        <option value="plex">Plex</option>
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
                    <ConnectionFields
                      provider={item.provider}
                      username={item.username}
                      minSeedDays={item.min_seed_days}
                      placeholder={secretPlaceholder(item.api_key_configured, SECRET_LABELS[item.provider] ?? "API key")}
                    />
                    <label className="check media-enabled">
                      <input {...nonCredentialInput} name="enabled" type="checkbox" defaultChecked={item.enabled} />
                      <span>{isMediaManager(item.provider) ? "Collect AI context" : "Use in storage scans"}</span>
                    </label>
                  </div>
                  <ActionFeedback status={actions[`media-save-${item.id}`]} />
                  {isMediaManager(item.provider) ? <p className="muted">
                    Media inventory: {item.inventory_captured_at
                      ? `${item.inventory_file_count ?? 0} files · Last complete snapshot ${formatDateTime(item.inventory_captured_at, timeZone)}`
                      : "Waiting for the first complete snapshot"}.
                    {item.inventory_status === "collection_failed" && " Latest collection failed; the previous snapshot is preserved. Collection retries automatically."}
                    {" Snapshots run hourly while AI context collection is enabled. The first snapshot establishes a baseline."}
                  </p> : <p className="muted">
                    {item.provider === "qbittorrent"
                      ? "Read during each storage usage scan. Downloads seeded for less than the minimum are never called safe. Leave the username and password empty if qBittorrent does not ask ServerSense to sign in."
                      : "Read during each storage usage scan. Any download Plex plays is never called safe."}
                  </p>}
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
                <h4>ADD INTEGRATION</h4>
                <div className="field-grid three">
                  <label>
                    Type
                    <select name="provider" value={newProvider} onChange={(event) => setNewProvider(event.target.value)}>
                      <option value="sonarr">Sonarr</option>
                      <option value="radarr">Radarr</option>
                      <option value="qbittorrent">qBittorrent</option>
                      <option value="plex">Plex</option>
                    </select>
                  </label>
                  <label>
                    Instance name
                    <input {...nonCredentialInput} name="name" placeholder="Movies or Anime" required />
                  </label>
                  <label>
                    URL
                    <input {...nonCredentialInput} name="url" type="url" placeholder={URL_EXAMPLES[newProvider]} required />
                  </label>
                </div>
                <div className="field-grid">
                  <ConnectionFields key={newProvider} provider={newProvider} required />
                  <label className="check media-enabled">
                    <input {...nonCredentialInput} name="enabled" type="checkbox" defaultChecked />
                    <span>{isMediaManager(newProvider) ? "Collect AI context" : "Use in storage scans"}</span>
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
          <Card className="settings-card" hidden={activeSection !== "integrations"} aria-label="Media library folders">
            <form {...nonCredentialInput} className="media-integrations" onSubmit={(event) => void saveMediaLibraries(event)}>
              <div className="settings-title">
                <span>
                  <Database />
                </span>
                <div>
                  <h2>Library folders</h2>
                  <p>
                    Choose each movie or TV library folder. ServerSense measures the files
                    and subfolders inside each title folder. Paths stay on the server.
                  </p>
                </div>
              </div>
              <p className="muted">
                {libraries.scan_captured_at
                  ? `${libraries.title_count ?? 0} ${(libraries.title_count ?? 0) === 1 ? "title" : "titles"} · ${libraries.file_count ?? 0} ${(libraries.file_count ?? 0) === 1 ? "file" : "files"} · ${libraries.library_display ?? "size unavailable"} · Last complete scan ${formatDateTime(libraries.scan_captured_at, timeZone)}.`
                  : libraries.roots.length
                    ? "Waiting for the first complete library scan."
                    : "No library folders are configured."}
                {libraries.scan_status === "collection_failed" &&
                  " Latest scan failed; the previous snapshot is preserved. Scanning retries automatically."}
                {general.demo_mode
                  ? " Demo mode does not scan library folders."
                  : " Scans run hourly after the folders are saved."}
              </p>
              {libraryDraft.map((root, index) => (
                <div className="media-integration-editor" key={root.id ?? `new-${index}`}>
                  <div className="field-grid three">
                    <label>
                      Library name
                      <input
                        {...nonCredentialInput}
                        value={root.name}
                        onChange={(event) =>
                          setLibraryDraft((current) =>
                            current.map((item, itemIndex) =>
                              itemIndex === index ? { ...item, name: event.target.value } : item,
                            ),
                          )
                        }
                        required
                      />
                    </label>
                    <label>
                      Type
                      <select
                        value={root.kind}
                        onChange={(event) =>
                          setLibraryDraft((current) =>
                            current.map((item, itemIndex) =>
                              itemIndex === index
                                ? { ...item, kind: event.target.value as "movie" | "tv" }
                                : item,
                            ),
                          )
                        }
                      >
                        <option value="movie">Movies</option>
                        <option value="tv">TV</option>
                      </select>
                    </label>
                    <label>
                      Container path
                      <input
                        {...nonCredentialInput}
                        value={root.path}
                        onChange={(event) =>
                          setLibraryDraft((current) =>
                            current.map((item, itemIndex) =>
                              itemIndex === index ? { ...item, path: event.target.value } : item,
                            ),
                          )
                        }
                        placeholder="/media/movies"
                        required
                      />
                    </label>
                  </div>
                  <div className="form-actions">
                    <button
                      className="secondary"
                      type="button"
                      onClick={() => void openLibraryPicker(index, root.path || undefined)}
                    >
                      <Folder size={16} /> Browse
                    </button>
                  </div>
                  {pickerIndex === index && (
                    <div
                      ref={pickerPanelRef}
                      className="library-picker"
                      role="dialog"
                      aria-label="Choose library folder"
                      tabIndex={-1}
                      onKeyDown={(event) => {
                        if (event.key === "Escape") closeLibraryPicker();
                      }}
                    >
                      <div className="library-picker-bar">
                        <span>
                          <strong>Choose library folder</strong>
                          <b>{picker?.path ?? "Available folders"}</b>
                        </span>
                        <button
                          className="secondary"
                          type="button"
                          onClick={closeLibraryPicker}
                        >
                          Close
                        </button>
                      </div>
                      {pickerLoading && <p className="muted">Loading folders…</p>}
                      {pickerError && (
                        <p className="form-error" role="alert">
                          {pickerError}{" "}
                          <button
                            className="secondary"
                            type="button"
                            onClick={() => void openLibraryPicker(index)}
                          >
                            Available folders
                          </button>
                        </p>
                      )}
                      <div className="form-actions">
                        {picker?.path && (
                          <button
                            className="secondary"
                            type="button"
                            disabled={pickerLoading}
                            onClick={() => void openLibraryPicker(index)}
                          >
                            Available folders
                          </button>
                        )}
                        {picker?.parent && (
                          <button
                            className="secondary"
                            type="button"
                            disabled={pickerLoading}
                            onClick={() => void openLibraryPicker(index, picker.parent ?? undefined)}
                          >
                            Up one folder
                          </button>
                        )}
                      </div>
                      <div className="library-picker-list">
                        {(picker?.directories ?? []).map((directory) => (
                          <button
                            className="secondary"
                            type="button"
                            key={directory.path}
                            disabled={pickerLoading}
                            onClick={() => void openLibraryPicker(index, directory.path)}
                          >
                            <Folder size={16} /> {directory.name}
                          </button>
                        ))}
                      </div>
                      {picker?.truncated && (
                        <p className="muted">Only the first folders in this directory are listed.</p>
                      )}
                      {picker?.selectable && picker.path && (
                        <button
                          className="primary"
                          type="button"
                          disabled={pickerLoading}
                          onClick={() => {
                            const chosen = picker.path;
                            if (!chosen) return;
                            setLibraryDraft((current) =>
                              current.map((item, itemIndex) =>
                                itemIndex === index ? { ...item, path: chosen } : item,
                              ),
                            );
                            closeLibraryPicker();
                          }}
                        >
                          Use this folder
                        </button>
                      )}
                    </div>
                  )}
                  <div className="form-actions">
                    <button
                      className="secondary danger"
                      type="button"
                      onClick={() => {
                        closeLibraryPicker();
                        setLibraryDraft((current) => current.filter((_, itemIndex) => itemIndex !== index));
                      }}
                    >
                      <Trash2 size={16} /> Remove folder
                    </button>
                  </div>
                </div>
              ))}
              <div className="form-actions">
                <button
                  className="secondary"
                  type="button"
                  disabled={libraryDraft.length >= 8}
                  onClick={() =>
                    setLibraryDraft((current) => [
                      ...current,
                      { name: "", path: "", kind: "movie" },
                    ])
                  }
                >
                  <Plus size={16} /> Add folder
                </button>
                <button className="primary" disabled={actions["library-save"]?.phase === "pending"}>
                  {actions["library-save"]?.phase === "pending" ? (
                    <LoaderCircle className="spin" size={16} />
                  ) : (
                    <Save size={16} />
                  )}
                  Save library folders
                </button>
              </div>
              <ActionFeedback status={actions["library-save"]} />
            </form>
          </Card>
          <StorageScanSettings
            initialConfig={shareUsage}
            active={activeSection === "integrations"}
            demoMode={Boolean(general.demo_mode)}
          />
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
