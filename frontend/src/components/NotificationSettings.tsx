import { type FormEvent, type ReactNode, useState } from "react";
import { BellRing, LoaderCircle, Mail, MessageSquare, Save, Smartphone, Webhook } from "lucide-react";
import { api } from "../api";
import { nonCredentialInput } from "../autofill";
import { ActionFeedback } from "./ActionFeedback";
import { type AlertConfig, savedAlertValues } from "./alertConfig";
import SettingsRow, { type RowTone } from "./SettingsRow";
import { Card } from "./UI";
import { useActionStatus } from "./useActionStatus";

type Provider = "webhook" | "discord" | "pushover" | "email";
const PROVIDERS: Array<{
  id: Provider;
  name: string;
  detail: string;
  icon: ReactNode;
  configured: (config: AlertConfig) => boolean;
}> = [
  {
    id: "discord",
    name: "Discord",
    detail: "Posts to a Discord channel",
    icon: <MessageSquare size={18} />,
    configured: (config) => config.discord_webhook_url_configured,
  },
  {
    id: "pushover",
    name: "Pushover",
    detail: "Sends a push notification to your phone",
    icon: <Smartphone size={18} />,
    configured: (config) => config.pushover_user_key_configured && config.pushover_app_token_configured,
  },
  {
    id: "email",
    name: "Email",
    detail: "Sends through your mail server",
    icon: <Mail size={18} />,
    configured: (config) => Boolean(config.smtp_host && config.email_from && config.email_to),
  },
  {
    id: "webhook",
    name: "Webhook",
    detail: "Sends JSON to a web address",
    icon: <Webhook size={18} />,
    configured: (config) => config.webhook_configured,
  },
];
/** Write-only values: blank keeps what is saved, and they never stay in the form. */
const SECRETS = [
  "webhook_url", "discord_webhook_url", "pushover_user_key", "pushover_app_token", "smtp_username", "smtp_password",
];
const placeholder = (configured: boolean, empty: string) =>
  configured ? "Configured — leave blank to keep" : empty;

function rowState(config: AlertConfig, provider: (typeof PROVIDERS)[number]): [string, RowTone] {
  const configured = provider.configured(config);
  if (config[`${provider.id}_enabled`]) return configured ? ["On", "good"] : ["Needs details", "warn"];
  return [configured ? "Off" : "Not set up", "neutral"];
}

function ProviderFields({ provider, config }: { provider: Provider; config: AlertConfig }) {
  if (provider === "webhook" || provider === "discord") {
    const discord = provider === "discord";
    return (
      <div className="field-grid single">
        <label>
          {discord ? "Discord webhook URL" : "Webhook URL"}
          <input
            {...nonCredentialInput}
            name={discord ? "discord_webhook_url" : "webhook_url"}
            type="url"
            placeholder={discord
              ? placeholder(config.discord_webhook_url_configured, "https://discord.com/api/webhooks/…")
              : placeholder(config.webhook_configured, "https://example.com/webhook")}
          />
          {discord && <small>In Discord: channel settings, Integrations, Webhooks.</small>}
        </label>
      </div>
    );
  }
  if (provider === "pushover") {
    return (
      <div className="field-grid">
        <label>
          User key
          <input {...nonCredentialInput} name="pushover_user_key" type="password" placeholder={placeholder(config.pushover_user_key_configured, "Pushover user key")} />
        </label>
        <label>
          Application token
          <input {...nonCredentialInput} name="pushover_app_token" type="password" placeholder={placeholder(config.pushover_app_token_configured, "Application API token")} />
        </label>
      </div>
    );
  }
  return (
    <>
      <div className="field-grid three">
        <label>
          SMTP host
          <input {...nonCredentialInput} name="smtp_host" defaultValue={config.smtp_host} placeholder="smtp.example.com" />
        </label>
        <label>
          Port
          <input {...nonCredentialInput} name="smtp_port" type="number" min="1" max="65535" required defaultValue={config.smtp_port} />
        </label>
        <label>
          Security
          <select name="smtp_security" defaultValue={config.smtp_security}>
            <option value="starttls">STARTTLS</option>
            <option value="tls">TLS / SSL</option>
            <option value="none">None</option>
          </select>
        </label>
      </div>
      <div className="field-grid">
        <label>
          SMTP username
          <input {...nonCredentialInput} name="smtp_username" placeholder={placeholder(config.smtp_username_configured, "Optional username")} />
        </label>
        <label>
          SMTP password
          <input {...nonCredentialInput} name="smtp_password" type="password" placeholder={placeholder(config.smtp_password_configured, "Optional password")} />
        </label>
        <label>
          From address
          <input {...nonCredentialInput} name="email_from" type="email" defaultValue={config.email_from} />
        </label>
        <label>
          To address
          <input {...nonCredentialInput} name="email_to" type="email" defaultValue={config.email_to} />
        </label>
      </div>
    </>
  );
}

export default function NotificationSettings({
  config,
  onConfigChange,
  active,
}: {
  config: AlertConfig;
  onConfigChange: (config: AlertConfig) => void;
  active: boolean;
}) {
  const { actions, runAction } = useActionStatus();
  const [openId, setOpenId] = useState<Provider | null>(null);
  const [changed, setChanged] = useState<ReadonlySet<Provider>>(new Set());
  const mark = (provider: Provider, unsaved: boolean) =>
    setChanged((current) => {
      if (current.has(provider) === unsaved) return current;
      const next = new Set(current);
      if (unsaved) next.add(provider);
      else next.delete(provider);
      return next;
    });
  // Each save sends every provider's saved values, so two must not overlap.
  const saving = PROVIDERS.some(({ id }) => actions[`save-${id}`]?.phase === "pending");

  const save = async (event: FormEvent<HTMLFormElement>, provider: Provider, name: string) => {
    event.preventDefault();
    const element = event.currentTarget;
    const values: Record<string, unknown> = Object.fromEntries(new FormData(element));
    values[`${provider}_enabled`] = values[`${provider}_enabled`] === "on";
    if ("smtp_port" in values) values.smtp_port = Number(values.smtp_port);
    mark(provider, false);
    await runAction(
      `save-${provider}`,
      `Saving ${name}…`,
      async () => {
        try {
          onConfigChange(await api<AlertConfig>("/api/settings/alerts", {
            method: "PUT",
            body: JSON.stringify({ ...savedAlertValues(config), ...values }),
          }));
        } catch (error) {
          mark(provider, true);
          throw error;
        }
        for (const key of SECRETS) {
          const input = element.elements.namedItem(key);
          if (input instanceof HTMLInputElement && input.value === values[key]) input.value = "";
        }
      },
      `${name} saved.`,
    );
  };
  const test = (provider: Provider, name: string) =>
    runAction(
      `test-${provider}`,
      `Testing ${name}…`,
      () => api<{ detail: string }>(`/api/settings/alerts/test/${provider}`, { method: "POST" }),
      (result) => result.detail,
    );

  const on = PROVIDERS.filter(({ id }) => config[`${id}_enabled`]).map(({ name }) => name);
  return (
    <Card className="settings-card" hidden={!active} aria-label="Notification settings">
      <span id="notifications" />
      <div className="settings-title with-action">
        <span><BellRing /></span>
        <div>
          <h2>Notification delivery</h2>
          <p>Choose where ServerSense sends alerts and finished SENSE answers.</p>
        </div>
      </div>
      <p className="muted settings-status">
        {on.length ? `Sending to ${on.join(", ")}.` : "Nothing is sent yet. Set up a provider to be notified outside ServerSense."}
      </p>
      <ul className="settings-rows" aria-label="Notification providers">
        {PROVIDERS.map((provider) => {
          const { id, name, detail, icon } = provider;
          const unsaved = changed.has(id);
          const [state, tone] = unsaved ? (["Unsaved changes", "warn"] as const) : rowState(config, provider);
          const saveStatus = actions[`save-${id}`];
          const testStatus = actions[`test-${id}`];
          return (
            <SettingsRow
              key={id}
              id={`notify-${id}`}
              icon={icon}
              name={name}
              detail={detail}
              state={state}
              tone={tone}
              open={openId === id}
              onToggle={() => setOpenId(openId === id ? null : id)}
            >
              <form
                {...nonCredentialInput}
                aria-label={`${name} notifications`}
                onChange={() => mark(id, true)}
                onSubmit={(event) => void save(event, id, name)}
              >
                <label className="check">
                  <input {...nonCredentialInput} name={`${id}_enabled`} type="checkbox" defaultChecked={config[`${id}_enabled`]} />
                  <span>Send notifications with {name}</span>
                </label>
                <ProviderFields provider={id} config={config} />
                {unsaved && <p className="muted">Save before sending a test.</p>}
                <ActionFeedback status={unsaved && saveStatus?.phase === "success" ? undefined : saveStatus} />
                <ActionFeedback status={testStatus} />
                <div className="form-actions row-actions">
                  <button className="secondary" type="button" disabled={unsaved || saving || testStatus?.phase === "pending"} onClick={() => void test(id, name)}>
                    {testStatus?.phase === "pending" && <LoaderCircle className="spin" size={16} />}
                    {testStatus?.phase === "pending" ? `Testing ${name}…` : `Test ${name}`}
                  </button>
                  <button className="primary" disabled={saving}>
                    {saveStatus?.phase === "pending" ? <LoaderCircle className="spin" size={16} /> : <Save size={16} />}
                    {saveStatus?.phase === "pending" ? "Saving…" : `Save ${name}`}
                  </button>
                </div>
              </form>
            </SettingsRow>
          );
        })}
      </ul>
    </Card>
  );
}
