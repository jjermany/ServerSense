import { type FormEvent, useEffect, useRef, useState } from "react";
import { Folder, HardDrive, LoaderCircle, RefreshCw, Save, SlidersHorizontal } from "lucide-react";
import { api, formatBytes } from "../api";
import { nonCredentialInput } from "../autofill";
import { formatDateTime } from "../timeFormat";
import { useTimeZone } from "../timeZoneContext";
import type { FileAccess, ShareScanInterval, ShareUsageConfig } from "../types";
import { ActionFeedback } from "./ActionFeedback";
import FolderPicker from "./FolderPicker";
import ScanProgressBar from "./ScanProgressBar";
import SettingsRow from "./SettingsRow";
import { Card } from "./UI";
import { useActionStatus } from "./useActionStatus";

const QUEUED_POLL_INTERVAL_MS = 10_000;
const SCANNING_POLL_INTERVAL_MS = 3_000;
const SCHEDULES: Record<ShareScanInterval, string> = {
  manual: "Manual only",
  daily: "Daily",
  weekly: "Weekly",
};
const MAX_EXCLUDED_SHARES = 50;
const FAILURES: Record<string, string> = {
  storage_unavailable: "The storage path is not mounted in the container.",
  storage_unreadable: "The storage path could not be read.",
  scan_runtime_limit: "The scan passed its one-hour limit.",
  scan_entry_limit: "The scan passed its file limit.",
  scan_share_limit: "The storage path has more top-level folders than a scan supports.",
  scan_error: "The scan stopped unexpectedly. Try Scan now again.",
};

const draftFrom = (config: ShareUsageConfig) => ({
  enabled: Boolean(config.enabled),
  path: config.path ?? "",
  interval: config.interval ?? "weekly",
  excluded: (config.excluded_shares ?? []).join(", "),
  access: config.file_access ?? ("read_only" as FileAccess),
});
const plural = (count: number, noun: string) =>
  `${count.toLocaleString()} ${noun}${count === 1 ? "" : "s"}`;

function failureText(config: ShareUsageConfig) {
  const reason = FAILURES[config.scan_failure ?? ""] ?? "The last scan did not finish.";
  const share = config.scan_failure_share
    ? ` It stopped while scanning ${config.scan_failure_share}; try excluding that share.`
    : "";
  return `Latest scan failed. ${reason}${share}`;
}

export default function StorageScanSettings({
  initialConfig,
  active,
  demoMode,
}: {
  initialConfig: ShareUsageConfig;
  active: boolean;
  demoMode: boolean;
}) {
  const { timeZone } = useTimeZone();
  const [config, setConfig] = useState(initialConfig);
  const [draft, setDraft] = useState(() => draftFrom(initialConfig));
  const { actions, runAction } = useActionStatus();
  // Nothing is configured yet, so the form is the first thing to see.
  const [open, setOpen] = useState(!initialConfig.enabled);
  const [picking, setPicking] = useState(false);
  // A poll that started before a save or scan request must not overwrite its result.
  const revisionRef = useRef(0);

  const busy = config.scan_status === "scanning" || Boolean(config.scan_requested);
  const scanning = config.scan_status === "scanning";
  const polling = active && busy && !demoMode;
  useEffect(() => {
    if (!polling) return;
    let cancelled = false;
    const poll = async () => {
      if (document.visibilityState === "hidden") return;
      const revision = revisionRef.current;
      try {
        const latest = await api<ShareUsageConfig>("/api/settings/share-usage");
        if (!cancelled && revision === revisionRef.current) setConfig(latest);
      } catch {
        // Keep the last known status; the next poll tries again.
      }
    };
    const timer = window.setInterval(() => void poll(), scanning ? SCANNING_POLL_INTERVAL_MS : QUEUED_POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [polling, scanning]);

  const applyUpdate = (updated: ShareUsageConfig) => {
    revisionRef.current += 1;
    setConfig(updated);
  };
  const save = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    await runAction(
      "save",
      "Saving storage scan…",
      async () => {
        const excluded = draft.excluded.split(",").map((name) => name.trim()).filter(Boolean);
        if (excluded.length > MAX_EXCLUDED_SHARES) {
          throw new Error(`At most ${MAX_EXCLUDED_SHARES} shares can be excluded.`);
        }
        const saved = await api<ShareUsageConfig>("/api/settings/share-usage", {
          method: "PUT",
          body: JSON.stringify({
            enabled: draft.enabled,
            path: draft.path.trim(),
            interval: draft.interval,
            excluded_shares: excluded,
            file_access: draft.access,
          }),
        });
        applyUpdate(saved);
        setDraft(draftFrom(saved));
      },
      "Storage scan saved.",
    );
  };
  const scanNow = () =>
    runAction(
      "scan",
      "Requesting scan…",
      async () =>
        applyUpdate(await api<ShareUsageConfig>("/api/settings/share-usage/scan", { method: "POST" })),
      "Scan requested. It starts within a minute.",
    );

  const saved = draftFrom(config);
  const dirty =
    draft.enabled !== saved.enabled ||
    draft.path !== saved.path ||
    draft.interval !== saved.interval ||
    draft.excluded !== saved.excluded ||
    draft.access !== saved.access;
  const saving = actions.save?.phase === "pending";
  const requesting = actions.scan?.phase === "pending";

  const status: string[] = [];
  if (!config.enabled) status.push("The storage scan is off.");
  else {
    if (scanning && !config.scan_progress) status.push("Scanning now. This can take several minutes.");
    else if (!scanning && config.scan_captured_at && config.scan_requested) status.push("A new scan is queued.");
    else if (!scanning && !config.scan_captured_at && config.scan_status !== "failed") {
      status.push("Waiting for the first scan.");
    }
    if (config.scan_captured_at) {
      status.push(
        `Last scan ${formatDateTime(config.scan_captured_at, timeZone)}: ${config.total_bytes == null ? "size unavailable" : formatBytes(config.total_bytes)} in ${plural(config.file_count ?? 0, "file")} across ${plural(config.share_count ?? 0, "share")}.`,
      );
    }
  }
  if (demoMode) status.push("Demo mode does not scan storage.");

  return (
    <Card className="settings-card" hidden={!active} aria-label="Storage usage scan">
      <div className="settings-title with-action">
        <span><HardDrive /></span>
        <div>
          <h2>Storage usage scan</h2>
          <p>Measures what each share and top-level folder takes up. It reads file names and sizes, never contents.</p>
        </div>
        <button
          className="secondary"
          type="button"
          disabled={!config.enabled || dirty || busy || requesting || saving}
          onClick={() => void scanNow()}
        >
          {requesting ? <LoaderCircle className="spin" size={16} /> : <RefreshCw size={16} />}
          Scan now
        </button>
      </div>
      {scanning && config.scan_progress && <ScanProgressBar progress={config.scan_progress} />}
      <p className="muted settings-status" role="status">{status.join(" ")}</p>
      <ActionFeedback status={actions.scan} />
      {config.enabled && config.scan_status === "failed" && (
        <p className="form-error" role="alert">
          {failureText(config)}
          {config.scan_captured_at && " The previous results are kept."}
        </p>
      )}
      {config.storage_writable === false && (
        <p className="settings-warning">
          Deleting is allowed, but the container can only read your storage. Downloads in qBittorrent
          can still be removed. For the others: {config.storage_help}
        </p>
      )}
      <ul className="settings-rows">
        <SettingsRow
          id="storage-scan-settings"
          icon={<SlidersHorizontal size={18} />}
          name="Scan settings"
          detail={config.enabled
            ? `${config.path}, ${(SCHEDULES[config.interval] ?? "Weekly").toLowerCase()}, ${config.file_access === "allow_delete" ? "deleting allowed" : "read-only"}`
            : "Choose what to scan and how often"}
          state={dirty ? "Unsaved changes" : config.enabled ? "On" : "Off"}
          tone={dirty ? "warn" : config.enabled ? "good" : "neutral"}
          open={open}
          onToggle={() => setOpen(!open)}
        >
          <form {...nonCredentialInput} onSubmit={(event) => void save(event)}>
            <label className="check">
              <input
                {...nonCredentialInput}
                type="checkbox"
                checked={draft.enabled}
                onChange={(event) => setDraft({ ...draft, enabled: event.target.checked })}
              />
              <span>Enable storage usage scan</span>
            </label>
            <div className="input-action">
              <label>
                Storage path
                <input
                  {...nonCredentialInput}
                  value={draft.path}
                  onChange={(event) => setDraft({ ...draft, path: event.target.value })}
                  placeholder="/mnt"
                  maxLength={240}
                  required={draft.enabled}
                />
              </label>
              <button className="secondary" type="button" onClick={() => setPicking(true)}>
                <Folder size={16} /> Browse
              </button>
            </div>
            {picking && (
              <FolderPicker
                endpoint="/api/settings/share-usage/directories"
                title="Choose storage folder"
                start={draft.path.trim() || undefined}
                onClose={() => setPicking(false)}
                onChoose={(path) => {
                  setDraft({ ...draft, path });
                  setPicking(false);
                }}
              />
            )}
            <p className="muted field-note">
              Map Unraid&apos;s /mnt to the container and choose /mnt, so each array disk and pool is
              measured separately. That one mapping covers /mnt/user too. A scan wakes sleeping disks.
            </p>
            <div className="field-grid three">
              <label>
                Schedule
                <select
                  value={draft.interval}
                  onChange={(event) => setDraft({ ...draft, interval: event.target.value as ShareScanInterval })}
                >
                  {Object.entries(SCHEDULES).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                </select>
              </label>
              <label>
                Excluded shares
                <input
                  {...nonCredentialInput}
                  value={draft.excluded}
                  onChange={(event) => setDraft({ ...draft, excluded: event.target.value })}
                  placeholder="backups, isos"
                />
                <small>Share names separated by commas, not paths.</small>
              </label>
              <label>
                File access
                <select
                  value={draft.access}
                  onChange={(event) => setDraft({ ...draft, access: event.target.value as FileAccess })}
                >
                  <option value="read_only">Read-only</option>
                  <option value="allow_delete">Allow deleting downloads</option>
                </select>
                <small>
                  {draft.access === "allow_delete"
                    ? "You can delete downloads you select on the Storage page after typing DELETE. SENSE never can."
                    : "ServerSense deletes nothing. The Storage page writes a command for you to run."}
                </small>
              </label>
            </div>
            <div className="form-actions">
              <button className="primary" disabled={saving}>
                {saving ? <LoaderCircle className="spin" size={16} /> : <Save size={16} />}
                Save storage scan
              </button>
            </div>
            <ActionFeedback status={actions.save} />
          </form>
        </SettingsRow>
      </ul>
    </Card>
  );
}
