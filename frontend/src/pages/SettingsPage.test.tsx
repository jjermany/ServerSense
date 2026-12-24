import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api";
import SettingsPage from "./SettingsPage";

vi.mock("../api", () => ({
  api: vi.fn(),
  formatBytes: (value: number) => `${value} B`,
}));

const shareUsageConfig = {
  enabled: false,
  path: "",
  interval: "weekly",
  excluded_shares: [] as string[],
  scan_status: "not_configured",
  scan_requested: false,
  scan_failure: null as string | null,
  scan_failure_share: null as string | null,
  scan_captured_at: null as string | null,
  scan_duration_seconds: null as number | null,
  layout: null as string | null,
  share_count: null as number | null,
  file_count: null as number | null,
  total_bytes: null as number | null,
};
const scannedShareUsage = {
  ...shareUsageConfig,
  enabled: true,
  path: "/mnt",
  excluded_shares: ["backups"],
  scan_status: "ready",
  scan_captured_at: "2026-10-21T18:00:00Z",
  layout: "unraid_disks",
  share_count: 4,
  file_count: 1234,
  total_bytes: 500,
};

const aiConfig = {
  provider: "openai_compatible",
  model: "local-model",
  endpoint: "http://local-model.test",
  api_key_configured: false,
  reasoning_effort: null as string | null,
  fallback_provider: "disabled",
  fallback_model: "",
  fallback_endpoint: "",
  fallback_api_key_configured: false,
  fallback_reasoning_effort: null as string | null,
  conversation_retention_days: 30,
  response_timeout_seconds: 300,
  notify_long_running_jobs: true,
  browser_notifications: false,
  proactive_insights: false,
  dashboard_summaries: false,
};
type AITestConfig = typeof aiConfig;

const REMOVED_FIELDS = [
  "context_window", "temperature", "max_output_tokens", "timeout_seconds", "max_runtime_seconds",
  "max_tool_calls", "tool_calling", "max_concurrent_jobs", "max_queued_jobs", "max_context_chars",
  "max_telemetry_chars", "background_threshold_seconds", "codex_reasoning_effort",
  "fallback_context_window", "fallback_temperature", "fallback_timeout_seconds", "fallback_tool_calling",
  "fallback_codex_reasoning_effort", "fallback_max_output_tokens",
];

const noReasoning = { model: "local-model", reasoning_options: [], default_reasoning: null, context_length: null, context_source: "unknown", supports_tools: null };
const thinkingToggle = { model: "qwen3:4b", reasoning_options: ["default", "off", "on"], default_reasoning: "default", context_length: 4096, context_source: "loaded", supports_tools: true };
const gptOssLevels = { model: "gpt-oss:20b", reasoning_options: ["low", "medium", "high"], default_reasoning: "medium", context_length: 131072, context_source: "model_max", supports_tools: true };

type Route = (path: string, options?: RequestInit) => unknown;
/** Default API double; a route returning undefined falls through to the defaults. */
function mockApi(ai: AITestConfig = aiConfig, route: Route = () => undefined) {
  vi.mocked(api).mockImplementation((path: string, options?: RequestInit) => {
    const custom = route(path, options);
    if (custom !== undefined) return custom instanceof Promise ? custom : Promise.resolve(custom);
    if (path.endsWith("/alerts")) return Promise.resolve(alertConfig);
    if (path.endsWith("/general")) return Promise.resolve(generalConfig);
    if (path === "/api/integrations") return Promise.resolve(integrationsConfig);
    if (path === "/api/settings/share-usage") return Promise.resolve(shareUsageConfig);
    if (path === "/api/settings/media-libraries") {
      return Promise.resolve({
        roots: [],
        scan_status: "not_configured",
        scan_captured_at: null,
        title_count: null,
        file_count: null,
        library_display: null,
      });
    }
    if (path.startsWith("/api/settings/ai/model-info")) return Promise.resolve(noReasoning);
    if (path.startsWith("/api/settings/ai/models")) return Promise.resolve({ models: [] });
    if (path === "/api/settings/ai/codex/models") return Promise.resolve({ models: [{ id: "gpt-5.4" }] });
    if (path.startsWith("/api/settings/ai/codex")) {
      return Promise.resolve({ signed_in: false, plan: null, login: null, limits: [], measured_at: "2030-01-01T00:00:00Z" });
    }
    if (path === "/api/settings/ai" && options?.method === "PUT") {
      const body = JSON.parse(String(options.body));
      delete body.api_key;
      delete body.fallback_api_key;
      return Promise.resolve({ ...ai, ...body });
    }
    return Promise.resolve(ai);
  });
}
const savedPayload = () => {
  const call = vi.mocked(api).mock.calls.find(([path, options]) => path === "/api/settings/ai" && options?.method === "PUT");
  return call ? JSON.parse(String(call[1]?.body)) : undefined;
};
const aiCard = () => screen.getByRole("region", { name: "SENSE AI settings" });
const openRow = (name: string) => fireEvent.click(screen.getByRole("button", { name: new RegExp(`^${name}`) }));
const modelInfoCalls = (target: "primary" | "fallback") =>
  vi.mocked(api).mock.calls.filter(([path]) => String(path).startsWith(`/api/settings/ai/model-info?target=${target}`));

const alertConfig = {
  free_percent_threshold: 10,
  forecast_days_threshold: 90,
  temperature_c_threshold: 50,
  notify_storage_low: true,
  notify_forecast_low: true,
  notify_disk_smart: true,
  notify_disk_temperature: true,
  notify_container_stopped: true,
  notify_sense_jobs: true,
  notify_ai_errors: true,
  webhook_enabled: false,
  webhook_configured: false,
  discord_enabled: false,
  discord_webhook_url_configured: false,
  pushover_enabled: false,
  pushover_user_key_configured: false,
  pushover_app_token_configured: false,
  email_enabled: false,
  smtp_host: "",
  smtp_port: 587,
  smtp_security: "starttls" as const,
  smtp_username_configured: false,
  smtp_password_configured: false,
  email_from: "",
  email_to: "",
};

const generalConfig = {
  server_name: "Test Tower",
  demo_mode: false,
  timezone: "America/Chicago",
  timezone_source: "environment" as const,
  timezone_configurable: false,
  timezone_warning: null,
};
const integrationsConfig = { available_providers: [], configured: [] };
type LibraryRootDraft = { id?: string; name: string; path: string; kind: string };

describe("AI settings", () => {
  beforeEach(() => {
    window.history.replaceState(null, "", "#ai");
    vi.mocked(api).mockReset();
    mockApi();
  });
  afterEach(cleanup);

  it("shows inventory freshness and preserves the last complete snapshot on collection failure", async () => {
    vi.mocked(api).mockImplementation((path) => {
      if (path === "/api/settings/general") return Promise.resolve(generalConfig);
      if (path === "/api/settings/alerts") return Promise.resolve(alertConfig);
      if (path === "/api/integrations") return Promise.resolve({
        available_providers: [], configured: [{
          id: 1, provider: "radarr", name: "Movies", enabled: true,
          url: "http://radarr", api_key_configured: true,
          inventory_status: "collection_failed", inventory_captured_at: "2026-10-21T18:00:00Z", inventory_file_count: 123,
        }],
      });
      if (path === "/api/settings/media-libraries") {
        return Promise.resolve({
          roots: [],
          scan_status: "not_configured",
          scan_captured_at: null,
          title_count: null,
          file_count: null,
          library_display: null,
        });
      }
      return Promise.resolve(aiConfig);
    });
    window.history.replaceState(null, "", "#integrations");
    render(<SettingsPage />);
    const status = await screen.findByText(/Media inventory: 123 files/);
    expect(status).toHaveTextContent(/Last complete snapshot/);
    expect(status).toHaveTextContent(/AM|PM/);
    expect(status).toHaveTextContent(/previous snapshot is preserved/);
    expect(status).toHaveTextContent(/Snapshots run hourly/);
  });

  it("shows one section at a time and preserves unsaved model input across navigation", async () => {
    window.history.replaceState(null, "", "#monitoring");
    render(<SettingsPage />);
    expect(await screen.findByRole("heading", { name: "General & monitoring" })).toBeVisible();
    expect(screen.queryByRole("heading", { name: "SENSE AI" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("link", { name: /SENSE AI/ }));
    fireEvent.change(screen.getByLabelText("Model"), { target: { value: "unsaved-model" } });
    fireEvent.click(screen.getByRole("link", { name: /Notifications/ }));
    expect(screen.getByRole("heading", { name: "Notification delivery" })).toBeVisible();
    expect(screen.queryByRole("button", { name: /^Add / })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("link", { name: /Integrations/ }));
    expect(screen.getByRole("heading", { name: "Media integrations" })).toBeVisible();
    fireEvent.click(screen.getByRole("link", { name: /SENSE AI/ }));
    expect(screen.getByLabelText("Model")).toHaveValue("unsaved-model");
  });

  it("auto-discovers Ollama models on load, preserves the selection, and offers manual entry", async () => {
    mockApi({ ...aiConfig, provider: "ollama", model: "qwen3.5:4b" }, (path) => path === "/api/settings/ai/models"
      ? { models: [{ id: "qwen3.5:4b", supports_tools: true }, { id: "llama3.2:3b", supports_tools: false }] }
      : undefined);
    render(<SettingsPage />);
    await waitFor(() => expect(screen.getByLabelText("Model").tagName).toBe("SELECT"));
    const picker = screen.getByLabelText("Model");
    expect(picker).toHaveValue("qwen3.5:4b");
    openRow("Main model");
    expect(screen.getByRole("option", { name: "llama3.2:3b (no tool support)" })).toBeInTheDocument();
    expect(vi.mocked(api).mock.calls.filter(([path]) => path === "/api/settings/ai/models")).toHaveLength(1);
    fireEvent.change(picker, { target: { value: "llama3.2:3b" } });
    expect(screen.getByLabelText("Model")).toHaveValue("llama3.2:3b");
    fireEvent.change(screen.getByLabelText("Model"), { target: { value: "__custom__" } });
    const manual = screen.getByLabelText("Model");
    expect(manual.tagName).toBe("INPUT");
    expect(manual).toHaveValue("llama3.2:3b");
    fireEvent.click(screen.getByRole("button", { name: "Refresh models" }));
    expect(await screen.findByText("Found 2 models.")).toBeVisible();
    expect(screen.getByLabelText("Model").tagName).toBe("SELECT");
  });

  it("explains that Grok and other compatible providers accept a /v1 base URL", async () => {
    mockApi({ ...aiConfig, provider: "openai_compatible", endpoint: "https://api.x.ai" });
    render(<SettingsPage />);
    expect(await screen.findByPlaceholderText("https://api.x.ai")).toBeInTheDocument();
    expect(screen.getByText(/https:\/\/api\.x\.ai for Grok/)).toBeInTheDocument();
    expect(screen.getByText(/trailing \/v1 is accepted/)).toBeInTheDocument();
  });

  it("does not auto-discover models before an endpoint is saved", async () => {
    mockApi({ ...aiConfig, provider: "ollama", endpoint: "" });
    render(<SettingsPage />);
    expect(await screen.findByLabelText("Model")).toHaveProperty("tagName", "INPUT");
    expect(screen.getByText(/ServerSense sizes the context automatically/)).toBeInTheDocument();
    expect(vi.mocked(api).mock.calls.some(([path]) => String(path).startsWith("/api/settings/ai/models"))).toBe(false);
  });
  it("excludes settings values from credential autofill", async () => {
    const { container } = render(<SettingsPage />);
    const model = await screen.findByLabelText("Model");
    expect(model).toHaveAttribute("autocomplete", "off");
    expect(model).toHaveAttribute("data-1p-ignore", "true");
    const credential = container.querySelector('input[name="api_key"]');
    expect(credential).toHaveAttribute("autocomplete", "off");
    expect(credential).toHaveAttribute("data-lpignore", "true");
  });

  it("shows one row per AI topic with no tuning knobs", async () => {
    const { container } = render(<SettingsPage />);
    await screen.findByLabelText("Model");
    const rows = within(aiCard()).getAllByRole("button", { expanded: false });
    expect(rows.map((row) => row.querySelector("b")?.textContent)).toEqual([
      "Main model", "Fallback model", "Automatic features", "History and time limit",
    ]);
    for (const field of REMOVED_FIELDS) {
      expect(container.querySelector(`[name="${field}"]`)).toBeNull();
    }
    for (const label of [/Context window/i, /Temperature/i, /Maximum tool calls/i, /Maximum runtime/i, /Concurrent AI jobs/i, /queued jobs/i, /Maximum AI context/i, /Maximum telemetry/i, /Background after/i, /Tool compatibility/i, /response tokens/i, /Codex reasoning/i]) {
      expect(within(aiCard()).queryByLabelText(label)).not.toBeInTheDocument();
    }
    expect(screen.getByLabelText("Conversation retention (days)")).toHaveValue(30);
  });
  it("shows loading progress and can retry a failed initial request", async () => {
    let rejectLoad: ((reason?: unknown) => void) | undefined;
    vi.mocked(api).mockImplementationOnce(
      () =>
        new Promise((_, reject) => {
          rejectLoad = reject;
        }),
    );

    render(<SettingsPage />);
    expect(screen.getByRole("status")).toHaveTextContent("Loading settings");

    rejectLoad?.(new Error("Settings service unavailable"));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Settings service unavailable",
    );

    vi.mocked(api).mockImplementation((path: string) => {
      if (path.endsWith("/alerts")) return Promise.resolve(alertConfig);
      if (path.endsWith("/general")) return Promise.resolve(generalConfig);
      if (path === "/api/integrations") return Promise.resolve(integrationsConfig);
      if (path === "/api/settings/media-libraries") {
        return Promise.resolve({ roots: [], scan_status: "not_configured" });
      }
      return Promise.resolve(aiConfig);
    });
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByRole("heading", { name: "SENSE AI" })).toBeVisible();
  });

  it("lets a Grok fallback reuse the saved primary API key", async () => {
    mockApi({
      ...aiConfig,
      provider: "openai_compatible",
      model: "grok-4.7",
      endpoint: "https://api.x.ai/v1",
      api_key_configured: true,
    });
    render(<SettingsPage />);
    fireEvent.change(await screen.findByLabelText("Fallback provider"), { target: { value: "openai_compatible" } });
    fireEvent.change(screen.getByLabelText(/Fallback endpoint/), { target: { value: "https://api.x.ai" } });
    expect(screen.getByPlaceholderText("Uses saved primary API key")).toBeInTheDocument();
  });

  it("saves an independent Ollama fallback and tests that saved connection", async () => {
    render(<SettingsPage />);
    const provider = await screen.findByLabelText("Fallback provider");
    fireEvent.change(provider, { target: { value: "ollama" } });
    fireEvent.change(screen.getByLabelText("Fallback model"), { target: { value: "llama-backup" } });
    fireEvent.change(screen.getByLabelText(/Fallback endpoint/), { target: { value: "http://ollama.test:11434" } });
    expect(screen.getByText(/Save to detect this model's context size/)).toBeInTheDocument();
    fireEvent.submit(provider.closest("form")!);
    await waitFor(() => {
      const payload = savedPayload();
      expect(payload.fallback_provider).toBe("ollama");
      expect(payload.fallback_model).toBe("llama-backup");
      expect(payload.fallback_endpoint).toBe("http://ollama.test:11434");
      expect(payload.model).toBe("local-model");
    });
    expect(modelInfoCalls("fallback").length).toBe(0);
    // Once saved, model details load for the fallback and its models are discovered automatically.
    await waitFor(() => expect(modelInfoCalls("fallback").length).toBeGreaterThan(0));
    await waitFor(() => expect(api).toHaveBeenCalledWith("/api/settings/ai/models?target=fallback", expect.anything()));
    openRow("Fallback model");
    fireEvent.click(screen.getByRole("button", { name: "Test fallback connection" }));
    await waitFor(() => expect(vi.mocked(api)).toHaveBeenCalledWith("/api/settings/ai/test?target=fallback", { method: "POST" }));
  });

  it("requires an explicit opt-in for proactive model explanations", async () => {
    render(<SettingsPage />);
    const optIn = await screen.findByLabelText(/Explain new alerts with SENSE/);
    expect(optIn).not.toBeChecked();

    fireEvent.click(optIn);
    fireEvent.submit(optIn.closest("form")!);

    await waitFor(() => {
      const update = vi
        .mocked(api)
        .mock.calls.find(
          ([path, options]) =>
            path === "/api/settings/ai" && options?.method === "PUT",
        );
      expect(update).toBeDefined();
      const payload = JSON.parse(String(update?.[1]?.body));
      expect(payload.proactive_insights).toBe(true);
      expect(payload.dashboard_summaries).toBe(false);
    });
  });

  it("offers a separate opt-in for cached dashboard summaries", async () => {
    render(<SettingsPage />);
    const summary = await screen.findByLabelText(/Add a cached AI dashboard summary/);
    expect(summary).not.toBeChecked();

    fireEvent.click(summary);
    fireEvent.submit(summary.closest("form")!);

    await waitFor(() => {
      const update = vi
        .mocked(api)
        .mock.calls.find(
          ([path, options]) =>
            path === "/api/settings/ai" &&
            options?.method === "PUT" &&
            JSON.parse(String(options.body)).dashboard_summaries === true,
        );
      expect(update).toBeDefined();
    });
  });

  it("links monitoring and integrations to working settings sections", async () => {
    render(<SettingsPage />);

    expect(await screen.findByRole("link", { name: /SENSE AI/ })).toHaveAttribute(
      "aria-current",
      "location",
    );
    const monitoringLink = screen.getByRole("link", { name: /General/ });
    expect(monitoringLink).toHaveAttribute(
      "href",
      "#monitoring",
    );
    fireEvent.click(monitoringLink);
    expect(monitoringLink).toHaveAttribute("aria-current", "location");
    expect(screen.getByRole("link", { name: /Integrations/ })).toHaveAttribute(
      "href",
      "#integrations",
    );
    expect(screen.getByText("Live monitoring")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("link", { name: /Notifications/ }));
    expect(screen.getByRole("button", { name: /^Webhook.*Not set up$/ })).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByText("Discord")).toBeInTheDocument();
    expect(screen.getByText("Pushover")).toBeInTheDocument();
    expect(screen.getByText("Email")).toBeInTheDocument();
  });

  it("allows a timezone fallback only when the container TZ is absent", async () => {
    const fallback = {
      ...generalConfig,
      timezone: "UTC",
      timezone_source: "default" as const,
      timezone_configurable: true,
    };
    vi.mocked(api).mockImplementation((path: string, options?: RequestInit) => {
      if (path.endsWith("/alerts")) return Promise.resolve(alertConfig);
      if (path === "/api/settings/general" && options?.method === "PUT") {
        return Promise.resolve({
          ...fallback,
          timezone: JSON.parse(String(options.body)).timezone,
        });
      }
      if (path.endsWith("/general")) return Promise.resolve(fallback);
      if (path === "/api/integrations") return Promise.resolve(integrationsConfig);
      if (path === "/api/settings/media-libraries") {
        return Promise.resolve({ roots: [], scan_status: "not_configured" });
      }
      return Promise.resolve(aiConfig);
    });
    render(<SettingsPage />);

    const timezone = await screen.findByLabelText(/Display timezone/);
    fireEvent.change(timezone, { target: { value: "America/Denver" } });
    fireEvent.submit(timezone.closest("form")!);

    await waitFor(() =>
      expect(api).toHaveBeenCalledWith("/api/settings/general", {
        method: "PUT",
        body: JSON.stringify({ timezone: "America/Denver" }),
      }),
    );
  });

  it("shows progress and success next to a save action", async () => {
    let finishSave: ((value: unknown) => void) | undefined;
    vi.mocked(api).mockImplementation((path: string, options?: RequestInit) => {
      if (path === "/api/settings/ai" && options?.method === "PUT") {
        return new Promise((resolve) => {
          finishSave = resolve;
        });
      }
      if (path.endsWith("/alerts")) return Promise.resolve(alertConfig);
      if (path.endsWith("/general")) return Promise.resolve(generalConfig);
      if (path === "/api/integrations") return Promise.resolve(integrationsConfig);
      if (path === "/api/settings/media-libraries") {
        return Promise.resolve({ roots: [], scan_status: "not_configured" });
      }
      return Promise.resolve(aiConfig);
    });

    render(<SettingsPage />);
    const save = await screen.findByRole("button", { name: "Save AI settings" });
    fireEvent.click(save);

    expect(screen.getByRole("button", { name: "Saving…" })).toBeDisabled();
    finishSave?.(aiConfig);

    expect(await screen.findByText("AI settings saved securely.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Save AI settings" })).toBeEnabled();
  });

  it("clears a previously saved AI API key without changing other settings", async () => {
    const configured = { ...aiConfig, api_key_configured: true };
    vi.mocked(api).mockImplementation((path: string, options?: RequestInit) => {
      if (path === "/api/settings/ai/api-key" && options?.method === "DELETE") {
        return Promise.resolve(aiConfig);
      }
      if (path.endsWith("/alerts")) return Promise.resolve(alertConfig);
      if (path.endsWith("/general")) return Promise.resolve(generalConfig);
      if (path === "/api/integrations") return Promise.resolve(integrationsConfig);
      if (path === "/api/settings/media-libraries") {
        return Promise.resolve({ roots: [], scan_status: "not_configured" });
      }
      return Promise.resolve(configured);
    });
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);

    render(<SettingsPage />);
    await screen.findByLabelText("Model");
    openRow("Main model");
    fireEvent.click(screen.getByRole("button", { name: "Clear saved key" }));

    await waitFor(() =>
      expect(api).toHaveBeenCalledWith("/api/settings/ai/api-key", {
        method: "DELETE",
      }),
    );
    expect(await screen.findByText("Saved AI API key cleared.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Clear saved key" })).not.toBeInTheDocument();
    confirm.mockRestore();
  });

  it("shows notification test progress and errors at the clicked provider", async () => {
    vi.mocked(api).mockImplementation((path: string, options?: RequestInit) => {
      if (path === "/api/settings/alerts/test/webhook" && options?.method === "POST") {
        return Promise.reject(new Error("Webhook delivery failed"));
      }
      if (path.endsWith("/alerts")) return Promise.resolve(alertConfig);
      if (path.endsWith("/general")) return Promise.resolve(generalConfig);
      if (path === "/api/integrations") return Promise.resolve(integrationsConfig);
      if (path === "/api/settings/media-libraries") {
        return Promise.resolve({ roots: [], scan_status: "not_configured" });
      }
      return Promise.resolve(aiConfig);
    });

    render(<SettingsPage />);
    fireEvent.click(await screen.findByRole("link", { name: /Notifications/ }));
    openRow("Webhook");
    fireEvent.click(screen.getByRole("button", { name: "Test Webhook" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Webhook delivery failed",
    );
    expect(screen.getByRole("button", { name: "Test Webhook" })).toBeEnabled();
  });

  it("saves the forecast lead time and notification categories", async () => {
    render(<SettingsPage />);

    const forecast = await screen.findByLabelText(
      "Notify before projected exhaustion (days)",
    );
    fireEvent.change(forecast, { target: { value: "180" } });
    fireEvent.click(screen.getByLabelText("Projected storage exhaustion"));
    fireEvent.submit(forecast.closest("form")!);

    await waitFor(() => {
      const update = vi
        .mocked(api)
        .mock.calls.find(
          ([path, options]) =>
            path === "/api/settings/alerts" && options?.method === "PUT",
        );
      expect(update).toBeDefined();
      const payload = JSON.parse(String(update?.[1]?.body));
      expect(payload.forecast_days_threshold).toBe(180);
      expect(payload.notify_forecast_low).toBe(false);
      expect(payload.notify_storage_low).toBe(true);
      expect(payload.notify_container_stopped).toBe(true);
      expect(payload.notify_sense_jobs).toBe(true);
      expect(payload.notify_ai_errors).toBe(true);
    });
  });

  it("saves one notification provider and leaves the others alone", async () => {
    window.history.replaceState(null, "", "#notifications");
    let reject = true;
    const saved = { ...alertConfig, email_enabled: true, smtp_host: "mail.test", email_from: "a@b.test", email_to: "c@d.test" };
    mockApi(aiConfig, (path, options) => {
      if (path !== "/api/settings/alerts") return undefined;
      if (options?.method !== "PUT") return saved;
      if (reject) return Promise.reject(new Error("Webhook url must use HTTP or HTTPS"));
      return { ...saved, discord_enabled: true, discord_webhook_url_configured: true };
    });
    render(<SettingsPage />);
    expect(await screen.findByText("Sending to Email.")).toBeVisible();
    openRow("Discord");
    const url = screen.getByLabelText(/Discord webhook URL/);
    fireEvent.click(screen.getByLabelText("Send notifications with Discord"));
    fireEvent.change(url, { target: { value: "https://discord.test/hook" } });
    expect(screen.getByRole("button", { name: /^Discord.*Unsaved changes$/ })).toBeVisible();
    expect(screen.getByRole("button", { name: "Test Discord" })).toBeDisabled();

    // A refused save keeps the input and stays marked as unsaved.
    fireEvent.click(screen.getByRole("button", { name: "Save Discord" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("must use HTTP");
    expect(url).toHaveValue("https://discord.test/hook");
    expect(screen.getByRole("button", { name: /^Discord.*Unsaved changes$/ })).toBeVisible();

    reject = false;
    fireEvent.click(screen.getByRole("button", { name: "Save Discord" }));
    expect(await screen.findByText("Discord saved.")).toBeVisible();
    // The credential does not stay in the form.
    expect(url).toHaveValue("");
    expect(screen.getByRole("button", { name: /^Discord.*On$/ })).toBeVisible();
    expect(screen.getByText("Sending to Discord, Email.")).toBeVisible();
    const puts = vi.mocked(api).mock.calls.filter(([path, options]) => path === "/api/settings/alerts" && options?.method === "PUT");
    const payload = JSON.parse(String(puts.at(-1)?.[1]?.body));
    expect(payload).toMatchObject({
      discord_enabled: true,
      discord_webhook_url: "https://discord.test/hook",
      email_enabled: true,
      smtp_host: "mail.test",
      free_percent_threshold: 10,
      notify_ai_errors: true,
    });
    expect(payload).not.toHaveProperty("smtp_password");
  });

  it("opens the AI row a link names and marks unsaved rows", async () => {
    window.history.replaceState(null, "", "#ai-features");
    render(<SettingsPage />);
    const features = await screen.findByRole("button", { name: /^Automatic features/ });
    expect(features).toHaveAttribute("aria-expanded", "true");
    expect(features).toHaveTextContent("1 of 4 on");
    fireEvent.click(screen.getByRole("checkbox", { name: "Explain new alerts with SENSE" }));
    expect(features).toHaveTextContent("Unsaved changes");
    openRow("Main model");
    expect(features).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(screen.getByRole("button", { name: "Save AI settings" }));
    expect(await screen.findByText("AI settings saved securely.")).toBeVisible();
    expect(features).toHaveTextContent("2 of 4 on");
  });

  it("points a signed-out Codex model at the ChatGPT account row", async () => {
    window.history.replaceState(null, "", "#ai-connection");
    mockApi({ ...aiConfig, provider: "codex", model: "gpt-5.4", endpoint: "" });
    render(<SettingsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Open ChatGPT account" }));
    expect(screen.getByRole("button", { name: /^ChatGPT account.*Not signed in$/ })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("button", { name: "Sign in with ChatGPT" })).toBeVisible();
  });

  it("chooses the storage path from a folder picker and explains a read-only mapping", async () => {
    window.history.replaceState(null, "", "#integrations");
    mockApi(aiConfig, (path) => {
      if (path === "/api/settings/share-usage") {
        return { ...shareUsageConfig, file_access: "allow_delete", storage_writable: false, storage_help: "Remove the extra mapping." };
      }
      if (path === "/api/settings/share-usage/directories") {
        return { path: null, parent: null, selectable: false, directories: [{ name: "/mnt", path: "/mnt" }], truncated: false };
      }
      if (path === "/api/settings/share-usage/directories?path=%2Fmnt") {
        return { path: "/mnt", parent: null, selectable: true, directories: [], truncated: false };
      }
      return undefined;
    });
    render(<SettingsPage />);
    expect(await screen.findByText(/Remove the extra mapping\./)).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Browse" }));
    fireEvent.click(await screen.findByRole("button", { name: "/mnt" }));
    fireEvent.click(await screen.findByRole("button", { name: "Use this folder" }));
    expect(screen.getByLabelText("Storage path")).toHaveValue("/mnt");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("saves mounted library folders for library scans", async () => {
    window.history.replaceState(null, "", "#integrations");
    mockApi(aiConfig, (path, options) => {
      if (path === "/api/settings/media-libraries" && options?.method === "PUT") {
        const body = JSON.parse(String(options.body));
        return {
          roots: body.roots.map((root: LibraryRootDraft, index: number) => ({
            ...root,
            id: root.id ?? `root${index}`,
          })),
          scan_status: "pending",
          scan_captured_at: null,
          title_count: null,
          file_count: null,
          library_display: null,
        };
      }
      return undefined;
    });
    render(<SettingsPage />);
    expect(await screen.findByRole("heading", { name: "Library folders" })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Add folder" }));
    fireEvent.change(screen.getByLabelText("Library name"), { target: { value: "Movies" } });
    fireEvent.change(screen.getByLabelText("Container path"), { target: { value: "/media/movies" } });
    fireEvent.click(screen.getByRole("button", { name: "Save library folders" }));
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        "/api/settings/media-libraries",
        expect.objectContaining({ method: "PUT" }),
      ),
    );
    expect(await screen.findByText("Library folders saved.")).toBeVisible();
    expect(screen.getByText(/Waiting for the first complete library scan/)).toBeVisible();
  });

  it("shows the last storage scan and saves its settings", async () => {
    window.history.replaceState(null, "", "#integrations");
    mockApi(aiConfig, (path, options) => {
      if (path !== "/api/settings/share-usage") return undefined;
      return options?.method === "PUT"
        ? { ...scannedShareUsage, ...JSON.parse(String(options.body)) }
        : scannedShareUsage;
    });
    render(<SettingsPage />);
    const card = within(await screen.findByRole("region", { name: "Storage usage scan" }));
    expect(card.getByLabelText("Enable storage usage scan")).toBeChecked();
    expect(card.getByLabelText("Storage path")).toHaveValue("/mnt");
    expect(card.getByText(/Last scan .*(AM|PM).*: 500 B in 1,234 files across 4 shares/)).toBeVisible();
    fireEvent.click(card.getByRole("button", { name: /Scan settings.*read-only/ }));

    fireEvent.change(card.getByLabelText("Schedule"), { target: { value: "daily" } });
    fireEvent.change(card.getByLabelText(/Excluded shares/), { target: { value: "backups, , isos " } });
    expect(card.getByLabelText(/File access/)).toHaveValue("read_only");
    fireEvent.change(card.getByLabelText(/File access/), { target: { value: "allow_delete" } });
    expect(card.getByRole("button", { name: "Scan now" })).toBeDisabled();
    fireEvent.click(card.getByRole("button", { name: "Save storage scan" }));
    expect(await card.findByText("Storage scan saved.")).toBeVisible();
    const put = vi.mocked(api).mock.calls.find(
      ([path, options]) => path === "/api/settings/share-usage" && options?.method === "PUT",
    );
    expect(JSON.parse(String(put?.[1]?.body))).toEqual({
      enabled: true, path: "/mnt", interval: "daily", excluded_shares: ["backups", "isos"],
      file_access: "allow_delete",
    });
    expect(card.getByRole("button", { name: /deleting allowed/ })).toBeVisible();
    expect(card.getByLabelText(/Excluded shares/)).toHaveValue("backups, isos");
    expect(card.getByRole("button", { name: "Scan now" })).toBeEnabled();
  });

  it("requests a storage scan and follows it without losing unsaved input", async () => {
    window.history.replaceState(null, "", "#integrations");
    let requested = false;
    mockApi(aiConfig, (path, options) => {
      if (path === "/api/settings/share-usage/scan" && options?.method === "POST") {
        requested = true;
        return { ...scannedShareUsage, scan_requested: true };
      }
      if (path === "/api/settings/share-usage") {
        return requested
          ? { ...scannedShareUsage, scan_status: "failed", scan_failure: "scan_entry_limit", scan_failure_share: "appdata" }
          : scannedShareUsage;
      }
      return undefined;
    });
    render(<SettingsPage />);
    const card = within(await screen.findByRole("region", { name: "Storage usage scan" }));
    vi.useFakeTimers();
    try {
      fireEvent.click(card.getByRole("button", { name: "Scan now" }));
      await act(async () => undefined);
      expect(api).toHaveBeenCalledWith("/api/settings/share-usage/scan", { method: "POST" });
      expect(card.getByText(/A new scan is queued/)).toBeVisible();
      fireEvent.change(card.getByLabelText("Storage path"), { target: { value: "/mnt/user" } });
      await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
      expect(card.getByRole("alert")).toHaveTextContent(/file limit.*appdata/);
      expect(card.getByLabelText("Storage path")).toHaveValue("/mnt/user");
      const calls = vi.mocked(api).mock.calls.length;
      await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
      expect(api).toHaveBeenCalledTimes(calls);
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows how far a running scan is and follows it closely", async () => {
    window.history.replaceState(null, "", "#integrations");
    let progress: object = {
      phase: "connecting", percent: null, current_share: null, items_checked: 0, expected_items: 2000,
      measured_bytes: 0, expected_bytes: null, elapsed_seconds: 5,
    };
    mockApi(aiConfig, (path) => path === "/api/settings/share-usage"
      ? { ...scannedShareUsage, scan_status: "scanning", scan_progress: progress }
      : undefined);
    render(<SettingsPage />);
    const card = within(await screen.findByRole("region", { name: "Storage usage scan" }));
    const bar = card.getByRole("progressbar", { name: "Storage scan progress" });
    expect(bar).not.toHaveAttribute("aria-valuenow");
    expect(card.getByText("Reading your connected apps")).toBeVisible();
    cleanup();

    vi.useFakeTimers();
    try {
      render(<SettingsPage />);
      await act(async () => undefined);
      progress = { ...progress, phase: "measuring", percent: 42, current_share: "Movies", items_checked: 884, elapsed_seconds: 130 };
      await act(async () => { await vi.advanceTimersByTimeAsync(3_000); });
      expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "42");
      expect(screen.getByText("42%")).toBeVisible();
      expect(screen.getByText("Measuring Movies")).toBeVisible();
      expect(screen.getByText("884 of about 2,000 files and folders. 2 minutes so far.")).toBeVisible();
      progress = { ...progress, phase: "checking", percent: 63, check_step: "history", check_done: 12500, check_total: 40000, seconds_left: 170 };
      await act(async () => { await vi.advanceTimersByTimeAsync(3_000); });
      expect(screen.getByText("Checking which downloads can be removed")).toBeVisible();
      expect(screen.getByText("12,500 of 40,000 import history records read. About 3 minutes left.")).toBeVisible();
    } finally {
      vi.useRealTimers();
    }
  });

  it("lists connected apps on one line each and keeps unsaved input while closed", async () => {
    window.history.replaceState(null, "", "#integrations");
    const app = (id: number, provider: string, name: string, more: object = {}) =>
      ({ id, provider, name, enabled: true, url: `http://${provider}:1`, api_key_configured: true, ...more });
    const configured = [
      app(1, "radarr", "Movies", { inventory_captured_at: "2026-10-21T18:00:00Z", inventory_file_count: 6214 }),
      app(2, "plex", "Living room", { enabled: false }),
    ];
    mockApi(aiConfig, (path, options) => {
      if (path === "/api/integrations/1" && options?.method === "PUT") return { id: 1 };
      return path === "/api/integrations" ? { available_providers: [], configured } : undefined;
    });
    render(<SettingsPage />);
    const card = within(await screen.findByRole("region", { name: "Media integration settings" }));
    const movies = card.getByRole("button", { name: /Movies Radarr at radarr:1 6,214 files/ });
    const plex = card.getByRole("button", { name: /Living room Plex at plex:1 Off/ });
    expect(card.queryByRole("textbox")).toBeNull();

    fireEvent.click(movies);
    expect(movies).toHaveAttribute("aria-expanded", "true");
    fireEvent.change(card.getByRole("textbox", { name: "Instance name" }), { target: { value: "Films" } });
    const form = card.getByRole("textbox", { name: "Instance name" }).closest("form")!;
    const secret = within(form).getByLabelText("API key");
    fireEvent.change(secret, { target: { value: "new-secret" } });
    // Opening another app closes this one, and says it still has unsaved input.
    fireEvent.click(plex);
    expect(card.getAllByRole("textbox", { name: "Instance name" })).toHaveLength(1);
    expect(movies).toHaveTextContent("Unsaved changes");
    fireEvent.click(movies);
    expect(card.getByRole("textbox", { name: "Instance name" })).toHaveValue("Films");

    fireEvent.submit(form);
    expect(await card.findByText("Changes saved.")).toBeVisible();
    expect(secret).toHaveValue("");
    expect(movies).not.toHaveTextContent("Unsaved changes");
  });

  it("opens a folder picker from the Browse button", async () => {
    window.history.replaceState(null, "", "#integrations");
    mockApi(aiConfig, (path) => {
      if (path === "/api/settings/media-libraries/directories") {
        return {
          path: null,
          parent: null,
          selectable: false,
          directories: [{ name: "/mnt/user", path: "/mnt/user" }],
          truncated: false,
        };
      }
      if (path === "/api/settings/media-libraries/directories?path=%2Fmnt%2Fuser") {
        return {
          path: "/mnt/user",
          parent: null,
          selectable: false,
          directories: [{ name: "Movies", path: "/mnt/user/Movies" }],
          truncated: false,
        };
      }
      if (path === "/api/settings/media-libraries/directories?path=%2Fmnt%2Fuser%2FMovies") {
        return {
          path: "/mnt/user/Movies",
          parent: "/mnt/user",
          selectable: true,
          directories: [],
          truncated: false,
        };
      }
      return undefined;
    });
    render(<SettingsPage />);
    expect(await screen.findByRole("heading", { name: "Library folders" })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Add folder" }));
    const library = screen.getByRole("region", { name: "Media library folders" });
    fireEvent.click(within(library).getByRole("button", { name: "Browse" }));
    fireEvent.click(await screen.findByRole("button", { name: "/mnt/user" }));
    fireEvent.click(await screen.findByRole("button", { name: "Movies" }));
    fireEvent.click(await screen.findByRole("button", { name: "Use this folder" }));
    expect(screen.getByLabelText("Container path")).toHaveValue("/mnt/user/Movies");
  });

  it("adds multiple independently named Radarr instances", async () => {
    vi.mocked(api).mockImplementation((path: string, options?: RequestInit) => {
      if (path === "/api/integrations" && options?.method === "POST") {
        return Promise.resolve({ id: 9 });
      }
      if (path === "/api/integrations") return Promise.resolve(integrationsConfig);
      if (path === "/api/settings/media-libraries") {
        return Promise.resolve({ roots: [], scan_status: "not_configured" });
      }
      if (path.endsWith("/alerts")) return Promise.resolve(alertConfig);
      if (path.endsWith("/general")) return Promise.resolve(generalConfig);
      return Promise.resolve(aiConfig);
    });
    render(<SettingsPage />);

    fireEvent.change(await screen.findByPlaceholderText("Movies or Anime"), {
      target: { value: "Anime" },
    });
    fireEvent.change(screen.getByPlaceholderText("http://radarr:7878"), {
      target: { value: "http://radarr-anime:7878" },
    });
    const key = screen.getByLabelText("API key", { selector: ".add-app input" });
    fireEvent.change(key, { target: { value: "anime-secret" } });
    fireEvent.submit(key.closest("form")!);

    await waitFor(() => {
      const create = vi
        .mocked(api)
        .mock.calls.find(
          ([path, options]) =>
            path === "/api/integrations" && options?.method === "POST",
        );
      expect(create).toBeDefined();
      expect(JSON.parse(String(create?.[1]?.body))).toMatchObject({
        provider: "radarr",
        name: "Anime",
        url: "http://radarr-anime:7878",
        api_key: "anime-secret",
        enabled: true,
      });
    });
  });

  it("adds qBittorrent with a sign-in and minimum seed time", async () => {
    mockApi(aiConfig, (path, options) =>
      path === "/api/integrations" && options?.method === "POST" ? { id: 9 } : undefined);
    render(<SettingsPage />);
    const name = await screen.findByPlaceholderText("Movies or Anime");
    const form = name.closest("form")!;
    fireEvent.click(screen.getByLabelText(/^qBittorrent/));
    fireEvent.change(name, { target: { value: "Downloads" } });
    fireEvent.change(screen.getByPlaceholderText("http://qbittorrent:8080"), { target: { value: "http://qb:8080" } });
    fireEvent.change(screen.getByLabelText("qBittorrent username"), { target: { value: "admin" } });
    fireEvent.change(screen.getByLabelText("qBittorrent password"), { target: { value: "secret" } });
    expect(screen.getByLabelText("Minimum seed time (days)")).toHaveValue(30);
    fireEvent.change(screen.getByLabelText("Minimum seed time (days)"), { target: { value: "14" } });
    fireEvent.submit(form);
    await waitFor(() => {
      const create = vi.mocked(api).mock.calls.find(
        ([path, options]) => path === "/api/integrations" && options?.method === "POST");
      expect(JSON.parse(String(create?.[1]?.body))).toEqual({
        provider: "qbittorrent", name: "Downloads", url: "http://qb:8080", api_key: "secret",
        username: "admin", min_seed_days: 14, enabled: true,
      });
    });
  });

  it("offers reasoning toggles and the detected context for an Ollama thinking model", async () => {
    mockApi({ ...aiConfig, provider: "ollama", model: "qwen3:4b", reasoning_effort: "on" }, (path) =>
      path.startsWith("/api/settings/ai/model-info?target=primary") ? thinkingToggle : undefined);
    render(<SettingsPage />);
    const reasoning = await screen.findByLabelText("Reasoning");
    expect(Array.from((reasoning as HTMLSelectElement).options).map((option) => option.textContent)).toEqual(["Model default", "Off", "On"]);
    expect(reasoning).toHaveValue("on");
    expect(screen.getByText("Higher reasoning can improve analysis but responds more slowly.")).toBeInTheDocument();
    expect(screen.getByText("Detected context: 4,096 tokens (loaded in Ollama)")).toBeInTheDocument();
    expect(api).toHaveBeenCalledWith("/api/settings/ai/model-info?target=primary&model=qwen3%3A4b", expect.objectContaining({ signal: expect.any(AbortSignal) }));
  });

  it("offers reasoning levels for gpt-oss and keeps a valid saved level", async () => {
    mockApi({ ...aiConfig, provider: "ollama", model: "gpt-oss:20b", reasoning_effort: "high" }, (path) =>
      path.startsWith("/api/settings/ai/model-info") ? gptOssLevels : undefined);
    render(<SettingsPage />);
    const reasoning = await screen.findByLabelText("Reasoning");
    expect(Array.from((reasoning as HTMLSelectElement).options).map((option) => option.textContent)).toEqual(["Low", "Medium", "High"]);
    expect(reasoning).toHaveValue("high");
  });

  it("hides reasoning when the model offers no options", async () => {
    render(<SettingsPage />);
    await waitFor(() => expect(modelInfoCalls("primary").length).toBeGreaterThan(0));
    await screen.findByLabelText("Model");
    expect(screen.queryByLabelText("Reasoning")).not.toBeInTheDocument();
    expect(screen.queryByText(/Detected context/)).not.toBeInTheDocument();
  });

  it("preselects the model default when the saved reasoning is not offered and saves it", async () => {
    mockApi({ ...aiConfig, provider: "ollama", model: "qwen3:4b", reasoning_effort: "high" }, (path) =>
      path.startsWith("/api/settings/ai/model-info") ? thinkingToggle : undefined);
    render(<SettingsPage />);
    const reasoning = await screen.findByLabelText("Reasoning");
    expect(reasoning).toHaveValue("default");
    fireEvent.click(screen.getByRole("button", { name: "Save AI settings" }));
    await waitFor(() => expect(savedPayload()?.reasoning_effort).toBe("default"));
  });

  it("edits the AI response timeout with a seconds or minutes unit", async () => {
    render(<SettingsPage />);
    const amount = await screen.findByLabelText("AI response timeout");
    const unit = screen.getByLabelText("AI response timeout unit");
    expect(amount).toHaveValue(5);
    expect(unit).toHaveValue("minutes");
    fireEvent.change(amount, { target: { value: "10" } });
    fireEvent.click(screen.getByRole("button", { name: "Save AI settings" }));
    await waitFor(() => expect(savedPayload()?.response_timeout_seconds).toBe(600));
  });

  it("shows and limits a timeout saved in seconds", async () => {
    mockApi({ ...aiConfig, response_timeout_seconds: 90 });
    render(<SettingsPage />);
    const amount = await screen.findByLabelText("AI response timeout");
    expect(amount).toHaveValue(90);
    expect(screen.getByLabelText("AI response timeout unit")).toHaveValue("seconds");
    expect(amount).toHaveAttribute("min", "30");
    expect(amount).toHaveAttribute("max", "3600");
    fireEvent.change(screen.getByLabelText("AI response timeout unit"), { target: { value: "minutes" } });
    expect(amount).toHaveAttribute("max", "60");
  });

  it("saves reasoning for both models without any removed tuning fields", async () => {
    const dispatched = vi.fn();
    window.addEventListener("serversense:ai-settings-updated", dispatched);
    mockApi(
      { ...aiConfig, provider: "ollama", model: "gpt-oss:20b", reasoning_effort: "medium", fallback_provider: "ollama", fallback_model: "qwen3:4b", fallback_endpoint: "http://backup.test:11434", fallback_reasoning_effort: "off" },
      (path) => {
        if (path.startsWith("/api/settings/ai/model-info?target=primary")) return gptOssLevels;
        if (path.startsWith("/api/settings/ai/model-info?target=fallback")) return thinkingToggle;
        return undefined;
      },
    );
    render(<SettingsPage />);
    fireEvent.change(await screen.findByLabelText("Reasoning"), { target: { value: "low" } });
    const fallbackReasoning = await screen.findByLabelText("Fallback reasoning");
    expect(fallbackReasoning).toHaveValue("off");
    fireEvent.change(fallbackReasoning, { target: { value: "on" } });
    fireEvent.change(within(aiCard()).getByLabelText("API key"), { target: { value: "new-secret" } });
    const infoCallsBeforeSave = modelInfoCalls("primary").length;
    fireEvent.click(screen.getByRole("button", { name: "Save AI settings" }));
    await waitFor(() => expect(savedPayload()).toBeDefined());
    const payload = savedPayload();
    expect(payload).toMatchObject({ reasoning_effort: "low", fallback_reasoning_effort: "on", api_key: "new-secret", conversation_retention_days: 30 });
    expect(payload).not.toHaveProperty("fallback_api_key");
    for (const field of REMOVED_FIELDS) expect(payload).not.toHaveProperty(field);
    expect(await screen.findByText("AI settings saved securely.")).toBeVisible();
    expect(within(aiCard()).getByLabelText("API key")).toHaveValue("");
    expect(dispatched).toHaveBeenCalled();
    // Model details refresh automatically from the newly saved settings.
    await waitFor(() => expect(modelInfoCalls("primary").length).toBeGreaterThan(infoCallsBeforeSave));
    window.removeEventListener("serversense:ai-settings-updated", dispatched);
  });

  it("keeps the form usable when model details fail and retries on request", async () => {
    let fail = true;
    mockApi({ ...aiConfig, provider: "ollama", model: "qwen3:4b" }, (path) => {
      if (!path.startsWith("/api/settings/ai/model-info")) return undefined;
      return fail ? Promise.reject(new Error("Ollama unreachable")) : thinkingToggle;
    });
    render(<SettingsPage />);
    expect(await screen.findByText(/Model details are unavailable right now/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Reasoning")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Save AI settings" }));
    await waitFor(() => expect(savedPayload()?.model).toBe("qwen3:4b"));
    // Saving refreshes model details; the quiet note and its Retry return when that attempt also fails.
    expect(await screen.findByText("AI settings saved securely.")).toBeVisible();
    await waitFor(() => expect(modelInfoCalls("primary")).toHaveLength(2));
    openRow("Main model");
    const retry = await screen.findByRole("button", { name: /Retry/ });
    fail = false;
    fireEvent.click(retry);
    expect(await screen.findByLabelText("Reasoning")).toBeInTheDocument();
  });

  it("describes automatically sized context", async () => {
    mockApi({ ...aiConfig, provider: "ollama", model: "qwen3:4b" }, (path) =>
      path.startsWith("/api/settings/ai/model-info")
        ? { ...thinkingToggle, context_length: 32768, context_source: "dynamic" }
        : undefined);
    render(<SettingsPage />);
    expect(await screen.findByText("Context: sized automatically up to 32,768 tokens")).toBeInTheDocument();
    expect(screen.queryByText(/Detected context/)).not.toBeInTheDocument();
  });

  it("shows Codex sign-in and Codex reasoning levels without an endpoint", async () => {
    mockApi({ ...aiConfig, provider: "codex", model: "gpt-5.4", endpoint: "", reasoning_effort: "medium" }, (path) =>
      path.startsWith("/api/settings/ai/model-info") ? { ...gptOssLevels, model: "gpt-5.4", context_length: null, context_source: "provider" } : undefined);
    const { container } = render(<SettingsPage />);
    expect(await screen.findByText("ChatGPT is not connected.")).toBeInTheDocument();
    expect(container.querySelector('input[name="endpoint"]')).toBeNull();
    const reasoning = await screen.findByLabelText("Reasoning");
    expect(reasoning).toHaveValue("medium");
    fireEvent.click(screen.getByRole("button", { name: "Save AI settings" }));
    await waitFor(() => expect(savedPayload()).toMatchObject({ provider: "codex", endpoint: "", reasoning_effort: "medium" }));
  });
});
