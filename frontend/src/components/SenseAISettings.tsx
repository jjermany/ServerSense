import { FormEvent, useEffect, useState } from "react";
import { flushSync } from "react-dom";
import { Bot, CircleUserRound, History, LifeBuoy, LoaderCircle, PlugZap, Save, Sparkles, Trash2 } from "lucide-react";
import { api } from "../api";
import { nonCredentialInput } from "../autofill";
import type { AIConfig, AIModelTarget } from "../types";
import { Card } from "./UI";
import CodexSettings from "./CodexSettings";
import CodexModelPicker from "./CodexModelPicker";
import DetectedModelPicker from "./DetectedModelPicker";
import { ActionFeedback } from "./ActionFeedback";
import SettingLine from "./SettingLine";
import SettingsRow, { type RowTone } from "./SettingsRow";
import { DetectedContext, ReasoningField } from "./ModelCapabilities";
import { useActionStatus } from "./useActionStatus";
import { effectiveReasoning, useModelInfo, type ModelInfoState } from "./useModelInfo";

type Draft = {
  provider: string;
  model: string;
  endpoint: string;
  apiKey: string;
  reasoning: string;
};

const DISCOVERABLE = new Set(["ollama", "openai_compatible"]);
const SETTINGS_UPDATED_EVENT = "serversense:ai-settings-updated";

type TimeoutUnit = "seconds" | "minutes";
const timeoutLimits = { seconds: { min: 30, max: 3600 }, minutes: { min: 1, max: 60 } };
/** Whole minutes read naturally as minutes; anything else stays in seconds. */
const timeoutDraft = (seconds: number): { amount: string; unit: TimeoutUnit } =>
  seconds % 60 === 0 ? { amount: String(seconds / 60), unit: "minutes" } : { amount: String(seconds), unit: "seconds" };

const primaryDraft = (config: AIConfig): Draft => ({
  provider: config.provider || "disabled",
  model: config.model ?? "",
  endpoint: config.endpoint ?? "",
  apiKey: "",
  reasoning: config.reasoning_effort ?? "",
});
const fallbackDraft = (config: AIConfig): Draft => ({
  provider: config.fallback_provider || "disabled",
  model: config.fallback_model ?? "",
  endpoint: config.fallback_endpoint ?? "",
  apiKey: "",
  reasoning: config.fallback_reasoning_effort ?? "",
});

const PROVIDER_NAMES: Record<string, string> = {
  ollama: "Ollama",
  openai_compatible: "an OpenAI-compatible API",
  codex: "ChatGPT",
};
const modelSummary = (model: string | null | undefined, provider: string) =>
  `${model || "No model chosen"} through ${PROVIDER_NAMES[provider] ?? provider}`;
const DEFAULT_REASONING = new Set(["", "default"]);
const sameReasoning = (left: string, right: string) =>
  left === right || (DEFAULT_REASONING.has(left) && DEFAULT_REASONING.has(right));
const sameDraft = (left: Draft, right: Draft) =>
  left.provider === right.provider &&
  left.model.trim() === right.model.trim() &&
  left.endpoint.trim() === right.endpoint.trim() &&
  left.apiKey === right.apiKey &&
  sameReasoning(left.reasoning, right.reasoning);

const ROW_IDS = ["connection", "fallback", "account", "features", "limits"] as const;
type RowId = (typeof ROW_IDS)[number];
/** Links such as #ai-fallback open that row. */
const rowFromHash = () => ROW_IDS.find((id) => window.location.hash === `#ai-${id}`);

/** What the backend currently has saved for a target; discovery, model details and tests use it. */
const savedConnection = (config: AIConfig, target: AIModelTarget) =>
  target === "primary"
    ? { provider: config.provider || "disabled", endpoint: config.endpoint ?? "", keyConfigured: config.api_key_configured }
    : {
        provider: config.fallback_provider || "disabled",
        endpoint: config.fallback_endpoint ?? "",
        keyConfigured: Boolean(config.fallback_api_key_configured),
      };

const isConnectionSaved = (draft: Draft, config: AIConfig, target: AIModelTarget) => {
  const saved = savedConnection(config, target);
  if (draft.provider !== saved.provider) return false;
  if (!DISCOVERABLE.has(draft.provider)) return true;
  return draft.endpoint.trim() === saved.endpoint.trim();
};

const connectionEndpoint = (value: string) => value.trim().replace(/\/+$/, "").replace(/\/v1$/i, "");
const sameConnection = (leftProvider: string, leftEndpoint: string, rightProvider: string, rightEndpoint: string) =>
  leftProvider === rightProvider && connectionEndpoint(leftEndpoint) === connectionEndpoint(rightEndpoint);

type ConnectionFieldsProps = {
  target: AIModelTarget;
  config: AIConfig;
  draft: Draft;
  onChange: (patch: Partial<Draft>) => void;
  info: ModelInfoState;
  retryInfo: () => void;
  clearKey: () => void;
  clearPending: boolean;
};

function ConnectionFields({ target, config, draft, onChange, info, retryInfo, clearKey, clearPending }: ConnectionFieldsProps) {
  const fallback = target === "fallback";
  const prefix = fallback ? "fallback_" : "";
  const idPrefix = fallback ? "ai-fallback" : "ai-primary";
  const saved = savedConnection(config, target);
  const connectionSaved = isConnectionSaved(draft, config, target);
  const active = draft.provider !== "disabled";
  const reusesPrimaryKey =
    fallback &&
    sameConnection(draft.provider, draft.endpoint, config.provider || "disabled", config.endpoint ?? "") &&
    Boolean(config.api_key_configured);
  const discoveryKey =
    connectionSaved && DISCOVERABLE.has(draft.provider) && saved.endpoint.trim()
      ? `${saved.provider}|${saved.endpoint}|${saved.keyConfigured || reusesPrimaryKey}`
      : null;

  return (
    <>
      <div className="field-grid">
        <div className="settings-field">
          <label htmlFor={`${idPrefix}-provider`}>{fallback ? "Fallback provider" : "Provider"}</label>
          <select
            {...nonCredentialInput}
            id={`${idPrefix}-provider`}
            name={`${prefix}provider`}
            value={draft.provider}
            onChange={(event) => onChange({ provider: event.target.value })}
          >
            <option value="disabled">{fallback ? "No fallback" : "Built-in answers, no model"}</option>
            <option value="ollama">Ollama-compatible</option>
            <option value="openai_compatible">OpenAI-compatible API</option>
            <option value="codex">Codex (ChatGPT subscription)</option>
          </select>
        </div>
        {active && (
          <div className="settings-field">
            <label htmlFor={`${idPrefix}-model`}>{fallback ? "Fallback model" : "Model"}</label>
            {draft.provider === "codex" ? (
              <CodexModelPicker
                id={`${idPrefix}-model`}
                name={`${prefix}model`}
                value={draft.model}
                onChange={(model) => onChange({ model })}
              />
            ) : (
              <DetectedModelPicker
                id={`${idPrefix}-model`}
                name={`${prefix}model`}
                target={target}
                provider={draft.provider}
                value={draft.model}
                onChange={(model) => onChange({ model })}
                savedConnectionKey={discoveryKey}
              />
            )}
            <DetectedContext state={info} />
          </div>
        )}
      </div>
      {active && draft.provider !== "codex" && (
        <div className="field-grid">
          <div className="settings-field">
            <label htmlFor={`${idPrefix}-endpoint`}>{fallback ? "Fallback endpoint" : "Endpoint"}</label>
            <input
              {...nonCredentialInput}
              id={`${idPrefix}-endpoint`}
              name={`${prefix}endpoint`}
              type="url"
              value={draft.endpoint}
              onChange={(event) => onChange({ endpoint: event.target.value })}
              placeholder={draft.provider === "ollama" ? "http://host.docker.internal:11434" : "https://api.x.ai"}
            />
            <small>
              {draft.provider === "ollama"
                ? "Your Ollama server address, e.g. http://host.docker.internal:11434 — ServerSense sizes the context automatically."
                : "The provider's base URL, e.g. https://api.x.ai for Grok. A trailing /v1 is accepted. Save the endpoint and API key before refreshing models."}
            </small>
          </div>
          <div className="credential-field">
            <div className="settings-field">
              <label htmlFor={`${idPrefix}-api-key`}>{fallback ? "Fallback API key" : "API key"}</label>
              <input
                {...nonCredentialInput}
                id={`${idPrefix}-api-key`}
                name={`${prefix}api_key`}
                type="password"
                value={draft.apiKey}
                onChange={(event) => onChange({ apiKey: event.target.value })}
                placeholder={
                  saved.keyConfigured
                    ? "Configured — leave blank to keep"
                    : reusesPrimaryKey
                      ? "Uses saved primary API key"
                      : "Optional for local endpoints"
                }
              />
            </div>
            {saved.keyConfigured && (
              <button type="button" className="secondary" onClick={clearKey} disabled={clearPending}>
                {clearPending ? <LoaderCircle className="spin" size={16} /> : <Trash2 size={16} />}
                {clearPending ? "Clearing…" : fallback ? "Clear saved fallback key" : "Clear saved key"}
              </button>
            )}
          </div>
        </div>
      )}
      {active && (
        <div className="field-grid">
          <ReasoningField
            id={`${idPrefix}-reasoning`}
            name={`${prefix}reasoning_effort`}
            label={fallback ? "Fallback reasoning" : "Reasoning"}
            state={info}
            value={draft.reasoning}
            onChange={(reasoning) => onChange({ reasoning })}
            onRetry={retryInfo}
            pendingSave={!connectionSaved && draft.model.trim() !== ""}
          />
        </div>
      )}
    </>
  );
}

/** Model details for one target, requested only for the saved connection shown on screen. */
function useTargetModelInfo(target: AIModelTarget, draft: Draft, config: AIConfig, revision: number) {
  const enabled = draft.provider !== "disabled" && isConnectionSaved(draft, config, target);
  const { state, retry } = useModelInfo(target, draft.model, enabled, revision);
  // The saved reasoning is the draft when the model offers it, otherwise the model's default.
  const reasoning = effectiveReasoning(draft.reasoning, state.status === "ready" ? state.info : undefined);
  return { state, retry, reasoning };
}

type Props = {
  config: AIConfig;
  onConfigChange: (config: AIConfig) => void;
  hidden: boolean;
};

export default function SenseAISettings({ config, onConfigChange, hidden }: Props) {
  const { actions, runAction } = useActionStatus();
  const [primary, setPrimary] = useState(() => primaryDraft(config));
  const [fallback, setFallback] = useState(() => fallbackDraft(config));
  const [retention, setRetention] = useState(String(config.conversation_retention_days));
  const [timeout, setResponseTimeout] = useState(() => timeoutDraft(config.response_timeout_seconds ?? 300));
  const [notifyLongJobs, setNotifyLongJobs] = useState(config.notify_long_running_jobs);
  const [browserNotifications, setBrowserNotifications] = useState(config.browser_notifications);
  const [proactiveInsights, setProactiveInsights] = useState(config.proactive_insights);
  const [dashboardSummaries, setDashboardSummaries] = useState(config.dashboard_summaries);
  const [infoRevision, setInfoRevision] = useState(0);
  const [chatGPTSignedIn, setChatGPTSignedIn] = useState<boolean>();
  // Without a model there is one thing to do here, so that row starts open.
  const [openRow, setOpenRow] = useState<RowId | null>(
    () => rowFromHash() ?? ((config.provider || "disabled") === "disabled" ? "connection" : null),
  );
  useEffect(() => {
    const follow = () => {
      const id = rowFromHash();
      if (id) setOpenRow(id);
    };
    window.addEventListener("hashchange", follow);
    return () => window.removeEventListener("hashchange", follow);
  }, []);
  const primaryInfo = useTargetModelInfo("primary", primary, config, infoRevision);
  const fallbackInfo = useTargetModelInfo("fallback", fallback, config, infoRevision);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (browserNotifications && "Notification" in window && Notification.permission === "default") {
      try {
        await Notification.requestPermission();
      } catch {
        // A blocked or unsupported permission prompt must not prevent saving settings.
      }
    }
    const payload: Record<string, unknown> = {
      provider: primary.provider,
      model: primary.model.trim(),
      endpoint: primary.provider === "codex" ? "" : primary.endpoint.trim(),
      reasoning_effort: primaryInfo.reasoning || "default",
      fallback_provider: fallback.provider,
      fallback_model: fallback.model.trim(),
      fallback_endpoint: fallback.provider === "codex" ? "" : fallback.endpoint.trim(),
      fallback_reasoning_effort: fallbackInfo.reasoning || "default",
      conversation_retention_days: Number(retention),
      response_timeout_seconds: Number(timeout.amount) * (timeout.unit === "minutes" ? 60 : 1),
      notify_long_running_jobs: notifyLongJobs,
      browser_notifications: browserNotifications,
      proactive_insights: proactiveInsights,
      dashboard_summaries: dashboardSummaries,
    };
    // Blank credential inputs are omitted so saved secrets are preserved.
    if (primary.apiKey) payload.api_key = primary.apiKey;
    if (fallback.apiKey) payload.fallback_api_key = fallback.apiKey;
    await runAction(
      "ai-save",
      "Saving AI settings…",
      async () => {
        const updated = await api<AIConfig>("/api/settings/ai", { method: "PUT", body: JSON.stringify(payload) });
        onConfigChange(updated);
        // Take over what was saved, unless it was edited again in the meantime.
        setPrimary((current) => (current === primary ? primaryDraft(updated) : { ...current, apiKey: "" }));
        setFallback((current) => (current === fallback ? fallbackDraft(updated) : { ...current, apiKey: "" }));
        setInfoRevision((current) => current + 1);
        window.dispatchEvent(new Event(SETTINGS_UPDATED_EVENT));
        return updated;
      },
      "AI settings saved securely.",
    );
  };

  const clearKey = async (target: AIModelTarget) => {
    const fallbackTarget = target === "fallback";
    const message = fallbackTarget
      ? "Clear the saved fallback API key? Other AI settings will be kept."
      : "Clear the saved AI API key? Other AI settings will be kept.";
    if (!window.confirm(message)) return;
    await runAction(
      fallbackTarget ? "fallback-clear" : "ai-key-clear",
      fallbackTarget ? "Clearing fallback key…" : "Clearing saved API key…",
      async () => {
        const updated = await api<AIConfig>(
          fallbackTarget ? "/api/settings/ai/fallback/api-key" : "/api/settings/ai/api-key",
          { method: "DELETE" },
        );
        onConfigChange(updated);
        return updated;
      },
      fallbackTarget ? "Saved fallback API key cleared." : "Saved AI API key cleared.",
    );
  };

  const testConnection = async (target: AIModelTarget) => {
    await runAction(
      target === "fallback" ? "fallback-test" : "ai-test",
      target === "fallback" ? "Testing fallback…" : "Testing model connection…",
      () =>
        api<{ detail: string }>(
          target === "fallback" ? "/api/settings/ai/test?target=fallback" : "/api/settings/ai/test",
          { method: "POST" },
        ),
      (result) => result.detail,
    );
  };

  const testButton = (target: AIModelTarget, unsavedConnection: boolean) => {
    const key = target === "fallback" ? "fallback-test" : "ai-test";
    const pending = actions[key]?.phase === "pending";
    return (
      <div className="ai-test-action">
        <button type="button" className="secondary" onClick={() => void testConnection(target)} disabled={pending || unsavedConnection}>
          {pending ? <LoaderCircle className="spin" size={16} /> : <PlugZap size={16} />}
          {pending ? "Testing…" : target === "fallback" ? "Test fallback connection" : "Test connection"}
        </button>
        {unsavedConnection && <span className="muted">Save before testing.</span>}
        <ActionFeedback status={actions[key]} />
      </div>
    );
  };

  const savePending = actions["ai-save"]?.phase === "pending";
  const usesCodex = primary.provider === "codex" || fallback.provider === "codex";
  const changed = {
    connection: !sameDraft(primary, primaryDraft(config)),
    fallback: !sameDraft(fallback, fallbackDraft(config)),
    features:
      proactiveInsights !== config.proactive_insights ||
      dashboardSummaries !== config.dashboard_summaries ||
      notifyLongJobs !== config.notify_long_running_jobs ||
      browserNotifications !== config.browser_notifications,
    limits:
      Number(retention) !== config.conversation_retention_days ||
      Number(timeout.amount) * (timeout.unit === "minutes" ? 60 : 1) !== (config.response_timeout_seconds ?? 300),
  };
  const unsaved = Object.values(changed).some(Boolean);
  const featureCount = [
    config.proactive_insights, config.dashboard_summaries, config.notify_long_running_jobs, config.browser_notifications,
  ].filter(Boolean).length;
  const row = (id: RowId, dirty: boolean, state: string, tone: RowTone = "neutral") => ({
    id: `ai-${id}`,
    state: dirty ? "Unsaved changes" : state,
    tone: dirty ? ("warn" as const) : tone,
    open: openRow === id,
    onToggle: () => setOpenRow(openRow === id ? null : id),
  });
  const modelRow = (id: "connection" | "fallback", provider: string) =>
    row(id, changed[id], provider === "disabled" ? "Off" : "On", provider === "disabled" ? "neutral" : "good");
  // Shown in the model rows, because the sign-in itself is a separate row.
  const signInHint = (provider: string) =>
    provider === "codex" && chatGPTSignedIn === false ? (
      <p className="model-capability-note">
        ChatGPT is not signed in.
        <button type="button" className="link-button" onClick={() => setOpenRow("account")}>Open ChatGPT account</button>
      </p>
    ) : null;
  const primaryProvider = config.provider || "disabled";
  const fallbackProvider = config.fallback_provider || "disabled";
  return (
    <Card className="settings-card" hidden={hidden} aria-label="SENSE AI settings">
      <span id="ai" />
      <div className="settings-title with-action">
        <span><Bot /></span>
        <div>
          <h2>SENSE AI</h2>
          <p>Choose the model that answers your questions. Context size and token limits are managed for you.</p>
        </div>
      </div>
      <p className="muted settings-status">
        SENSE only reads the data ServerSense collects. It cannot run commands, delete files, or
        change Docker or Unraid. Monitoring and alerts work without a model.
      </p>
      <form
        {...nonCredentialInput}
        className="settings-list-form"
        onSubmit={(event) => void submit(event)}
        onInvalidCapture={(event) => {
          // The browser cannot point at a field in a closed row, so open the first one it rejects.
          const field = event.target as HTMLElement;
          if (event.currentTarget.querySelector(":invalid") !== field) return;
          const id = field.closest(".settings-row-body")?.id.replace("ai-", "");
          if (id) flushSync(() => setOpenRow(id as RowId));
        }}
      >
        <ul className="settings-rows" aria-label="SENSE AI settings">
          <SettingsRow
            {...modelRow("connection", primaryProvider)}
            icon={<Bot size={18} />}
            name="Main model"
            detail={primaryProvider === "disabled"
              ? "Built-in answers only, without a model"
              : modelSummary(config.model, primaryProvider)}
          >
            <ConnectionFields
              target="primary"
              config={config}
              draft={primary}
              onChange={(patch) => setPrimary((current) => ({ ...current, ...patch }))}
              info={primaryInfo.state}
              retryInfo={primaryInfo.retry}
              clearKey={() => void clearKey("primary")}
              clearPending={actions["ai-key-clear"]?.phase === "pending"}
            />
            {signInHint(primary.provider)}
            {primary.provider === "disabled" ? (
              <p className="model-capability-note">
                ServerSense answers questions about current readings itself. Choose a provider to let a model answer.
              </p>
            ) : (
              testButton("primary", changed.connection)
            )}
            <ActionFeedback status={actions["ai-key-clear"]} />
          </SettingsRow>
          <SettingsRow
            {...modelRow("fallback", fallbackProvider)}
            icon={<LifeBuoy size={18} />}
            name="Fallback model"
            detail={fallbackProvider === "disabled"
              ? "Answers when the main model is unavailable"
              : modelSummary(config.fallback_model, fallbackProvider)}
          >
            <p className="muted">
              Tried once when the main model is unavailable, rate limited, or out of allowance.
            </p>
            <ConnectionFields
              target="fallback"
              config={config}
              draft={fallback}
              onChange={(patch) => setFallback((current) => ({ ...current, ...patch }))}
              info={fallbackInfo.state}
              retryInfo={fallbackInfo.retry}
              clearKey={() => void clearKey("fallback")}
              clearPending={actions["fallback-clear"]?.phase === "pending"}
            />
            {signInHint(fallback.provider)}
            {fallback.provider !== "disabled" && testButton("fallback", changed.fallback)}
            <ActionFeedback status={actions["fallback-clear"]} />
          </SettingsRow>
          {usesCodex && (
            <SettingsRow
              {...row(
                "account",
                false,
                chatGPTSignedIn === undefined ? "Checking" : chatGPTSignedIn ? "Connected" : "Not signed in",
                chatGPTSignedIn === undefined ? "neutral" : chatGPTSignedIn ? "good" : "warn",
              )}
              icon={<CircleUserRound size={18} />}
              name="ChatGPT account"
              detail="Sign-in and usage for your subscription"
            >
              <CodexSettings onSignedInChange={setChatGPTSignedIn} />
            </SettingsRow>
          )}
          <SettingsRow
            {...row("features", changed.features, `${featureCount} of 4 on`, featureCount ? "good" : "neutral")}
            icon={<Sparkles size={18} />}
            name="Automatic features"
            detail="Alert explanations, dashboard summary and answer notifications"
          >
            <ul className="settings-rows inner">
              <SettingLine
                htmlFor="proactive_insights"
                name="Explain new alerts with SENSE"
                detail="Adds a short explanation after an alert is recorded."
              >
                <input {...nonCredentialInput} className="switch" id="proactive_insights" name="proactive_insights" type="checkbox" aria-describedby="proactive_insights-detail" checked={proactiveInsights} onChange={(event) => setProactiveInsights(event.target.checked)} />
              </SettingLine>
              <SettingLine
                htmlFor="dashboard_summaries"
                name="Add a cached AI dashboard summary"
                detail="Written every six hours, or sooner after new alerts or media activity. The first takes about five minutes to appear."
              >
                <input {...nonCredentialInput} className="switch" id="dashboard_summaries" name="dashboard_summaries" type="checkbox" aria-describedby="dashboard_summaries-detail" checked={dashboardSummaries} onChange={(event) => setDashboardSummaries(event.target.checked)} />
              </SettingLine>
              <SettingLine
                htmlFor="notify_long_running_jobs"
                name="Long-running job notifications"
                detail="Tells you when a long SENSE answer is ready."
              >
                <input {...nonCredentialInput} className="switch" id="notify_long_running_jobs" name="notify_long_running_jobs" type="checkbox" aria-describedby="notify_long_running_jobs-detail" checked={notifyLongJobs} onChange={(event) => setNotifyLongJobs(event.target.checked)} />
              </SettingLine>
              <SettingLine
                htmlFor="browser_notifications"
                name="Browser notifications"
                detail="Shows those notices on this device. Your browser asks for permission."
              >
                <input {...nonCredentialInput} className="switch" id="browser_notifications" name="browser_notifications" type="checkbox" aria-describedby="browser_notifications-detail" checked={browserNotifications} onChange={(event) => setBrowserNotifications(event.target.checked)} />
              </SettingLine>
            </ul>
          </SettingsRow>
          <SettingsRow
            {...row(
              "limits",
              changed.limits,
              `${config.conversation_retention_days} ${config.conversation_retention_days === 1 ? "day" : "days"}`,
            )}
            icon={<History size={18} />}
            name="History and time limit"
            detail="How long chats are kept and answers may take"
          >
            <div className="field-grid">
              <div className="settings-field">
                <label htmlFor="ai-retention">Conversation retention (days)</label>
                <input {...nonCredentialInput} id="ai-retention" name="conversation_retention_days" type="number" min="1" max="365" required value={retention} onChange={(event) => setRetention(event.target.value)} />
                <small>Older conversations and their messages are removed automatically.</small>
              </div>
              <div className="settings-field">
                <label htmlFor="ai-response-timeout">AI response timeout</label>
                <div className="timeout-row">
                  <input {...nonCredentialInput} id="ai-response-timeout" name="response_timeout" type="number" inputMode="numeric" step="1" required min={timeoutLimits[timeout.unit].min} max={timeoutLimits[timeout.unit].max} value={timeout.amount} onChange={(event) => setResponseTimeout((current) => ({ ...current, amount: event.target.value }))} />
                  <select aria-label="AI response timeout unit" value={timeout.unit} onChange={(event) => setResponseTimeout((current) => ({ ...current, unit: event.target.value as TimeoutUnit }))}>
                    <option value="seconds">Seconds</option>
                    <option value="minutes">Minutes</option>
                  </select>
                </div>
                <small>From 30 seconds to 60 minutes, for answers and dashboard summaries. Increase it for slow local models.</small>
              </div>
            </div>
          </SettingsRow>
        </ul>
        <ActionFeedback status={unsaved && actions["ai-save"]?.phase === "success" ? undefined : actions["ai-save"]} />
        <div className="form-actions">
          {unsaved && !savePending && <span className="settings-row-state warn">Unsaved changes</span>}
          <button className="primary" disabled={savePending}>
            {savePending ? <LoaderCircle className="spin" size={16} /> : <Save size={16} />}
            {savePending ? "Saving…" : "Save AI settings"}
          </button>
        </div>
      </form>
    </Card>
  );
}
