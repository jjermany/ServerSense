import { type FormEvent, type ReactNode, useState } from "react";
import { Clapperboard, Download, LoaderCircle, Play, Plug, Plus, Save, Trash2, Tv } from "lucide-react";
import { api } from "../api";
import { nonCredentialInput } from "../autofill";
import { formatDateTime } from "../timeFormat";
import { useTimeZone } from "../timeZoneContext";
import { ActionFeedback } from "./ActionFeedback";
import SettingsRow, { type RowTone } from "./SettingsRow";
import { Card } from "./UI";
import { useActionStatus } from "./useActionStatus";

export type ConnectedApp = {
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
};
export type IntegrationsConfig = {
  available_providers: Array<{
    key: string;
    name: string;
    description: string;
    read_only: boolean;
  }>;
  configured: ConnectedApp[];
};

type Provider = { label: string; purpose: string; url: string; icon: ReactNode };
const PROVIDERS: Record<string, Provider> = {
  radarr: { label: "Radarr", purpose: "Movies", url: "http://radarr:7878", icon: <Clapperboard size={18} /> },
  sonarr: { label: "Sonarr", purpose: "TV shows", url: "http://sonarr:8989", icon: <Tv size={18} /> },
  qbittorrent: { label: "qBittorrent", purpose: "Downloads", url: "http://qbittorrent:8080", icon: <Download size={18} /> },
  plex: { label: "Plex", purpose: "Playback", url: "http://plex:32400", icon: <Play size={18} /> },
};
const UNKNOWN: Provider = { label: "App", purpose: "", url: "", icon: <Plug size={18} /> };
const providerOf = (key: string) => PROVIDERS[key] ?? UNKNOWN;
const isMediaManager = (provider: string) => provider === "sonarr" || provider === "radarr";
const enabledLabel = (provider: string) =>
  isMediaManager(provider) ? "Collect AI context" : "Use in storage scans";

function appState(app: ConnectedApp): [string, RowTone] {
  if (!app.enabled) return ["Off", "neutral"];
  if (!isMediaManager(app.provider)) return ["On", "good"];
  if (app.inventory_status === "collection_failed") return ["Last update failed", "warn"];
  if (!app.inventory_captured_at) return ["Waiting for first update", "neutral"];
  const files = app.inventory_file_count ?? 0;
  return [`${files.toLocaleString()} ${files === 1 ? "file" : "files"}`, "good"];
}

function appNote(app: ConnectedApp, timeZone: string) {
  if (app.provider === "qbittorrent") {
    return "Read during each storage usage scan. Downloads seeded for less than the minimum are never called safe. Leave the username and password empty if qBittorrent does not ask ServerSense to sign in.";
  }
  if (app.provider === "plex") {
    return "Read during each storage usage scan. Any download Plex plays is never called safe.";
  }
  const snapshot = app.inventory_captured_at
    ? `${app.inventory_file_count ?? 0} files. Last complete snapshot ${formatDateTime(app.inventory_captured_at, timeZone)}`
    : "Waiting for the first complete snapshot";
  const failed = app.inventory_status === "collection_failed"
    ? " Latest collection failed; the previous snapshot is preserved. Collection retries automatically."
    : "";
  return `Media inventory: ${snapshot}.${failed} Snapshots run hourly while AI context collection is enabled.`;
}

function ConnectionFields({ provider, app }: { provider: string; app?: ConnectedApp }) {
  const saved = app?.api_key_configured ? "Configured — leave blank to keep" : undefined;
  if (provider !== "qbittorrent") {
    return (
      <label>
        {provider === "plex" ? "Plex token" : "API key"}
        <input {...nonCredentialInput} name="api_key" type="password" placeholder={saved} required={!app} />
      </label>
    );
  }
  return (
    <>
      <label>
        qBittorrent username
        <input {...nonCredentialInput} name="username" defaultValue={app?.username} maxLength={160} />
      </label>
      <label>
        qBittorrent password
        <input {...nonCredentialInput} name="api_key" type="password" placeholder={saved} />
      </label>
      <label>
        Minimum seed time (days)
        <input {...nonCredentialInput} name="min_seed_days" type="number" min="0" max="3650" step="1" defaultValue={app?.min_seed_days ?? 30} required />
      </label>
    </>
  );
}

const requestBody = (form: FormData) =>
  JSON.stringify({
    provider: form.get("provider"),
    name: form.get("name"),
    url: form.get("url"),
    api_key: form.get("api_key") || null,
    ...(form.get("provider") === "qbittorrent" && {
      username: form.get("username") || null,
      min_seed_days: Number(form.get("min_seed_days") ?? 30),
    }),
    enabled: form.get("enabled") === "on",
  });

export default function MediaIntegrations({
  initialConfig,
  active,
}: {
  initialConfig: IntegrationsConfig;
  active: boolean;
}) {
  const { timeZone } = useTimeZone();
  const { actions, runAction } = useActionStatus();
  const [apps, setApps] = useState(initialConfig.configured);
  const [openId, setOpenId] = useState<number | null>(null);
  const [adding, setAdding] = useState(false);
  const [newProvider, setNewProvider] = useState("radarr");
  const [changed, setChanged] = useState<ReadonlySet<number>>(new Set());

  const refresh = async () => setApps((await api<IntegrationsConfig>("/api/integrations")).configured);
  const markChanged = (id: number, value: boolean) =>
    setChanged((current) => {
      if (current.has(id) === value) return current;
      const next = new Set(current);
      if (value) next.add(id);
      else next.delete(id);
      return next;
    });
  const pending = (key: string) => actions[key]?.phase === "pending";

  const add = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const body = requestBody(new FormData(event.currentTarget));
    await runAction(
      "add",
      "Adding app…",
      async () => {
        await api("/api/integrations", { method: "POST", body });
        // It is saved now, so the form with its credential goes away even if the refresh fails.
        setAdding(false);
        await refresh();
      },
      "App added.",
    );
  };
  const save = async (event: FormEvent<HTMLFormElement>, id: number) => {
    event.preventDefault();
    const form = event.currentTarget;
    const body = requestBody(new FormData(form));
    await runAction(
      `save-${id}`,
      "Saving…",
      async () => {
        await api(`/api/integrations/${id}`, { method: "PUT", body });
        // Never leave a submitted credential sitting in the form after saving.
        const secret = form.elements.namedItem("api_key");
        if (secret instanceof HTMLInputElement) secret.value = "";
        markChanged(id, false);
        await refresh();
      },
      "Changes saved.",
    );
  };
  const test = (id: number) =>
    runAction(
      `test-${id}`,
      "Testing connection…",
      () => api<{ detail: string }>(`/api/integrations/${id}/test`, { method: "POST" }),
      (result) => result.detail,
    );
  const remove = async (app: ConnectedApp) => {
    if (!window.confirm(`Remove ${app.name} and its collected activity?`)) return;
    await runAction(
      "remove",
      "Removing app…",
      async () => {
        await api(`/api/integrations/${app.id}`, { method: "DELETE" });
        setOpenId(null);
        await refresh();
      },
      `${app.name} removed.`,
    );
  };
  const showForm = adding || apps.length === 0;

  return (
    <Card className="settings-card" hidden={!active} aria-label="Media integration settings">
      <span id="integrations" />
      <div className="settings-title with-action">
        <span><Plug /></span>
        <div>
          <h2>Media integrations</h2>
          <p>The apps ServerSense reads to explain what your media is doing and which downloads you still need.</p>
        </div>
        {apps.length > 0 && (
          <button
            type="button"
            className="secondary"
            aria-expanded={adding}
            onClick={() => setAdding(!adding)}
          >
            {adding ? "Cancel" : <><Plus size={16} aria-hidden="true" /> Add app</>}
          </button>
        )}
      </div>
      {showForm && (
        <form {...nonCredentialInput} className="add-app" onSubmit={(event) => void add(event)}>
          <fieldset className="app-choice">
            <legend>Which app?</legend>
            {Object.entries(PROVIDERS).map(([key, provider]) => (
              <label key={key} className={key}>
                <input
                  type="radio"
                  name="provider"
                  value={key}
                  checked={newProvider === key}
                  onChange={() => setNewProvider(key)}
                />
                <span aria-hidden="true">{provider.icon}</span>
                <b>{provider.label}</b>
                <small>{provider.purpose}</small>
              </label>
            ))}
          </fieldset>
          <div className="field-grid">
            <label>
              Instance name
              <input {...nonCredentialInput} name="name" placeholder="Movies or Anime" required />
            </label>
            <label>
              URL
              <input {...nonCredentialInput} name="url" type="url" placeholder={providerOf(newProvider).url} required />
            </label>
            <ConnectionFields key={newProvider} provider={newProvider} />
          </div>
          <label className="check">
            <input {...nonCredentialInput} name="enabled" type="checkbox" defaultChecked />
            <span>{enabledLabel(newProvider)}</span>
          </label>
          <div className="form-actions">
            <button className="primary" disabled={pending("add")}>
              {pending("add") ? <LoaderCircle className="spin" size={16} /> : <Plus size={16} />}
              Add {providerOf(newProvider).label}
            </button>
          </div>
        </form>
      )}
      <ActionFeedback status={actions.add} />
      <ActionFeedback status={actions.remove} />
      {apps.length > 0 && (
        <ul className="settings-rows" aria-label="Connected apps">
          {apps.map((app) => {
            const provider = providerOf(app.provider);
            const unsaved = changed.has(app.id);
            const [state, tone] = unsaved ? (["Unsaved changes", "warn"] as const) : appState(app);
            return (
              <SettingsRow
                key={app.id}
                id={`app-${app.id}`}
                icon={provider.icon}
                tint={app.provider}
                name={app.name}
                detail={`${provider.label} at ${app.url.replace(/^https?:\/\//, "")}`}
                state={state}
                tone={tone}
                open={openId === app.id}
                onToggle={() => setOpenId(openId === app.id ? null : app.id)}
              >
                <form
                  {...nonCredentialInput}
                  onSubmit={(event) => void save(event, app.id)}
                  onChange={() => markChanged(app.id, true)}
                >
                  <input type="hidden" name="provider" value={app.provider} />
                  <div className="field-grid">
                    <label>
                      Instance name
                      <input {...nonCredentialInput} name="name" defaultValue={app.name} required />
                    </label>
                    <label>
                      URL
                      <input {...nonCredentialInput} name="url" type="url" defaultValue={app.url} required />
                    </label>
                    <ConnectionFields provider={app.provider} app={app} />
                  </div>
                  <label className="check">
                    <input {...nonCredentialInput} name="enabled" type="checkbox" defaultChecked={app.enabled} />
                    <span>{enabledLabel(app.provider)}</span>
                  </label>
                  <p className="muted">{appNote(app, timeZone)}</p>
                  <ActionFeedback status={actions[`save-${app.id}`]} />
                  <ActionFeedback status={actions[`test-${app.id}`]} />
                  <div className="form-actions row-actions">
                    <button className="secondary danger" type="button" disabled={pending("remove")} onClick={() => void remove(app)}>
                      <Trash2 size={16} /> Remove
                    </button>
                    <button className="secondary" type="button" disabled={pending(`test-${app.id}`)} onClick={() => void test(app.id)}>
                      {pending(`test-${app.id}`) && <LoaderCircle className="spin" size={16} />}
                      Test connection
                    </button>
                    <button className="primary" disabled={pending(`save-${app.id}`)}>
                      {pending(`save-${app.id}`) ? <LoaderCircle className="spin" size={16} /> : <Save size={16} />}
                      Save changes
                    </button>
                  </div>
                </form>
              </SettingsRow>
            );
          })}
        </ul>
      )}
    </Card>
  );
}
