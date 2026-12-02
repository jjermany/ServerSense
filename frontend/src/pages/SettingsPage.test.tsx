import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api";
import SettingsPage from "./SettingsPage";

vi.mock("../api", () => ({ api: vi.fn() }));

const aiConfig = {
  provider: "openai_compatible",
  model: "local-model",
  endpoint: "http://local-model.test",
  api_key_configured: false,
  context_window: 8192,
  temperature: 0.2,
  timeout_seconds: 30,
  max_tool_calls: 5,
  max_output_tokens: 512,
  proactive_insights: false,
  dashboard_summaries: false,
};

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

describe("AI settings", () => {
  beforeEach(() => {
    window.history.replaceState(null, "", "#ai");
    vi.mocked(api).mockClear();
    vi.mocked(api).mockImplementation((path: string) => {
      if (path.endsWith("/alerts")) return Promise.resolve(alertConfig);
      if (path.endsWith("/general")) return Promise.resolve(generalConfig);
      if (path === "/api/integrations")
        return Promise.resolve(integrationsConfig);
      return Promise.resolve(aiConfig);
    });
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
    expect(screen.queryByRole("button", { name: "Add instance" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("link", { name: /Integrations/ }));
    expect(screen.getByRole("heading", { name: "Media integrations" })).toBeVisible();
    fireEvent.click(screen.getByRole("link", { name: /SENSE AI/ }));
    expect(screen.getByLabelText("Model")).toHaveValue("unsaved-model");
  });

  it("offers discovered Ollama models as a selectable list with a manual option", async () => {
    vi.mocked(api).mockImplementation((path: string) => {
      if (path.endsWith("/alerts")) return Promise.resolve(alertConfig);
      if (path.endsWith("/general")) return Promise.resolve(generalConfig);
      if (path === "/api/integrations") return Promise.resolve(integrationsConfig);
      if (path === "/api/settings/ai/models") return Promise.resolve({
        models: [{ id: "qwen3.5:4b", supports_tools: true }, { id: "llama3.2:3b", supports_tools: null }],
      });
      return Promise.resolve({ ...aiConfig, provider: "ollama", model: "qwen3.5:4b" });
    });
    render(<SettingsPage />);
    const textInput = await screen.findByLabelText("Model");
    expect(textInput.tagName).toBe("INPUT");
    fireEvent.click(screen.getByRole("button", { name: /Refresh/ }));
    expect(await screen.findByText("Found 2 models.")).toBeVisible();
    const picker = screen.getByLabelText("Model");
    expect(picker.tagName).toBe("SELECT");
    expect(picker).toHaveValue("qwen3.5:4b");
    expect(screen.getByRole("option", { name: "llama3.2:3b" })).toBeInTheDocument();
    fireEvent.change(picker, { target: { value: "llama3.2:3b" } });
    expect(screen.getByLabelText("Model")).toHaveValue("llama3.2:3b");
    fireEvent.change(screen.getByLabelText("Model"), { target: { value: "__custom__" } });
    const manual = screen.getByLabelText("Model");
    expect(manual.tagName).toBe("INPUT");
    expect(manual).toHaveValue("llama3.2:3b");
  });

  it("excludes settings values from credential autofill and saves Codex reasoning", async () => {
    const { container } = render(<SettingsPage />);
    const model = await screen.findByLabelText("Model");
    expect(model).toHaveAttribute("autocomplete", "off");
    expect(model).toHaveAttribute("data-1p-ignore", "true");
    const credential = container.querySelector('input[name="api_key"]');
    expect(credential).toHaveAttribute("autocomplete", "off");
    expect(credential).toHaveAttribute("data-lpignore", "true");
    fireEvent.change(screen.getByLabelText(/Codex reasoningHigher/), { target: { value: "high" } });
    fireEvent.submit(model.closest("form")!);
    await waitFor(() => expect(api).toHaveBeenCalledWith("/api/settings/ai", expect.objectContaining({
      method: "PUT", body: expect.stringContaining('"codex_reasoning_effort":"high"'),
    })));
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
      return Promise.resolve(aiConfig);
    });
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByRole("heading", { name: "SENSE AI" })).toBeVisible();
  });

  it("explains that provider inactivity can stop a job before maximum runtime", async () => {
    render(<SettingsPage />);

    expect(await screen.findByText("Provider inactivity timeout (seconds)")).toBeInTheDocument();
    expect(screen.getByText(/This can stop a stalled request before the overall job runtime limit/)).toBeInTheDocument();
    expect(screen.getByText(/Provider inactivity and connection limits can stop a request sooner/)).toBeInTheDocument();
  });

  it("saves an independent Ollama fallback and tests that saved connection", async () => {
    render(<SettingsPage />);
    const provider = await screen.findByLabelText("Fallback provider");
    fireEvent.change(provider, { target: { value: "ollama" } });
    fireEvent.change(screen.getByLabelText("Fallback model"), { target: { value: "llama-backup" } });
    fireEvent.change(screen.getByLabelText(/Fallback endpoint/), { target: { value: "http://ollama.test:11434" } });
    fireEvent.change(screen.getByLabelText("Fallback context window"), { target: { value: "8192" } });
    fireEvent.submit(provider.closest("form")!);
    await waitFor(() => {
      const call = vi.mocked(api).mock.calls.find(([path, options]) => path === "/api/settings/ai" && options?.method === "PUT");
      const payload = JSON.parse(String(call?.[1]?.body));
      expect(payload.fallback_provider).toBe("ollama");
      expect(payload.fallback_model).toBe("llama-backup");
      expect(payload.fallback_context_window).toBe(8192);
      expect(payload.model).toBe("local-model");
    });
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
      expect(payload.max_tool_calls).toBe(5);
      expect(payload.max_output_tokens).toBe(512);
      expect(payload.timeout_seconds).toBe(30);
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
    expect(screen.getByRole("button", { name: /Save notification providers/ })).toBeInTheDocument();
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
      return Promise.resolve(configured);
    });
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);

    render(<SettingsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Clear saved key" }));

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
      return Promise.resolve(aiConfig);
    });

    render(<SettingsPage />);
    fireEvent.click(await screen.findByRole("link", { name: /Notifications/ }));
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
    });
  });

  it("adds multiple independently named Radarr instances", async () => {
    vi.mocked(api).mockImplementation((path: string, options?: RequestInit) => {
      if (path === "/api/integrations" && options?.method === "POST") {
        return Promise.resolve({ id: 9 });
      }
      if (path === "/api/integrations") return Promise.resolve(integrationsConfig);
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
    const key = screen.getByLabelText("API key", {
      selector: '.media-integration-editor.add input',
    });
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
});
