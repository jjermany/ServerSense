import { useRef, useState } from "react";
import { Copy, LoaderCircle, TerminalSquare } from "lucide-react";
import { Link } from "react-router-dom";
import { api, formatBytes } from "../api";
import { SLOW_REFRESH_INTERVAL_MS, useLiveQuery } from "../hooks/useLiveQuery";
import type { DownloadCleanup as Cleanup, DownloadCommands, DownloadItem } from "../types";
import { Card, Empty, StaleNotice } from "./UI";

const INITIAL_ITEMS = 20;
const MAX_SELECTED = 250;
const COMMAND_LABELS = {
  qbittorrent: "Command for downloads in qBittorrent",
  files: "Command for downloads not in qBittorrent",
  leftovers: "Command for leftovers",
};
const downloads = (value: number) => `${value.toLocaleString()} download${value === 1 ? "" : "s"}`;

function details(item: DownloadItem) {
  return [
    item.titles.join(", "),
    item.in_qbittorrent ? "" : "Not in qBittorrent",
    !item.in_qbittorrent && item.unchanged_days !== undefined ? `Last changed ${item.unchanged_days} day${item.unchanged_days === 1 ? "" : "s"} before the scan` : "",
    item.seeding_days === null ? "" : `Seeded ${item.seeding_days.toLocaleString()} days`,
    item.ratio === null ? "" : `Ratio ${item.ratio}`,
    `${item.file_count.toLocaleString()} file${item.file_count === 1 ? "" : "s"}`,
  ].filter(Boolean).join(" · ");
}

function CommandBox({ command }: { command: DownloadCommands["commands"][number] }) {
  const field = useRef<HTMLTextAreaElement>(null);
  const [message, setMessage] = useState("");
  const label = COMMAND_LABELS[command.kind];
  const copy = async () => {
    try {
      // Browsers only offer the clipboard API over HTTPS; most installs use plain HTTP.
      if (navigator.clipboard) await navigator.clipboard.writeText(command.command);
      else {
        field.current?.select();
        if (!document.execCommand("copy")) throw new Error("copy");
      }
      setMessage("Copied.");
    } catch {
      field.current?.select();
      setMessage("Press Ctrl+C or Command+C to copy the selected command.");
    }
  };
  return (
    <div className="cleanup-command">
      <label>
        {label} ({downloads(command.count)}, {formatBytes(command.bytes)})
        <textarea ref={field} readOnly rows={7} spellCheck={false} value={command.command} />
      </label>
      <div className="cleanup-actions">
        <button type="button" className="secondary" onClick={() => void copy()}>
          <Copy size={16} aria-hidden="true" /> Copy command
        </button>
        <span role="status">{message}</span>
      </div>
    </div>
  );
}

function DownloadPicker({ items, label, leftovers = false }: {
  items: DownloadItem[];
  label: string;
  leftovers?: boolean;
}) {
  const [selected, setSelected] = useState<string[]>([]);
  const [showAll, setShowAll] = useState(false);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<DownloadCommands & { key: string }>();
  // A refresh can withdraw a download, so only items still listed count.
  const chosen = items.filter((item) => selected.includes(item.id));
  const chosenKey = chosen.map((item) => item.id).join(",");
  const chosenBytes = chosen.reduce((sum, item) => sum + item.reclaimable_bytes, 0);
  const commands = result?.key === chosenKey ? result : undefined;
  const choose = (ids: string[]) => {
    setSelected(ids);
    setError("");
  };
  const create = async () => {
    setCreating(true);
    setError("");
    setResult(undefined);
    try {
      const created = await api<DownloadCommands>("/api/storage/downloads/command", {
        method: "POST",
        body: JSON.stringify({ ids: chosen.map((item) => item.id) }),
      });
      setResult({ ...created, key: chosenKey });
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The command could not be created.");
    } finally {
      setCreating(false);
    }
  };
  return (
    <>
      <div className="cleanup-actions">
        {!leftovers && (
        <button
          type="button"
          className="secondary"
          disabled={creating}
          onClick={() => choose(items.slice(0, MAX_SELECTED).map((item) => item.id))}
        >
          {items.length > MAX_SELECTED ? `Select largest ${MAX_SELECTED}` : "Select all"}
        </button>
        )}
        <button type="button" className="secondary" disabled={creating || !chosen.length} onClick={() => choose([])}>
          Clear
        </button>
        <span role="status">
          {chosen.length > 0 ? `${downloads(chosen.length)} selected, ${formatBytes(chosenBytes)}` : "Nothing selected"}
        </span>
      </div>
      <ul className="usage-list cleanup-list" aria-label={label}>
        {(showAll ? items : items.slice(0, INITIAL_ITEMS)).map((item) => {
          const checked = selected.includes(item.id);
          return (
            <li key={item.id}>
              <label>
                <input
                  type="checkbox"
                  checked={checked}
                  disabled={creating || (!checked && chosen.length >= MAX_SELECTED)}
                  onChange={() => choose(checked
                    ? selected.filter((id) => id !== item.id)
                    : [...selected, item.id])}
                />
                <span>{item.name}<small>{details(item)}</small></span>
              </label>
              <b>{formatBytes(item.reclaimable_bytes)}</b>
            </li>
          );
        })}
      </ul>
      {items.length > INITIAL_ITEMS && (
        <button type="button" className="secondary usage-toggle" aria-expanded={showAll} onClick={() => setShowAll(!showAll)}>
          {showAll ? `Show first ${INITIAL_ITEMS}` : `Show all ${items.length}`}
        </button>
      )}
      <div className="cleanup-actions">
        <button type="button" className="primary" disabled={creating || !chosen.length} onClick={() => void create()}>
          {creating
            ? <LoaderCircle className="spin" size={16} aria-hidden="true" />
            : <TerminalSquare size={16} aria-hidden="true" />}
          {creating ? "Checking qBittorrent…" : "Create delete command"}
        </button>
      </div>
      {error && <div className="form-error" role="alert">{error}</div>}
      {commands && (
        <>
          {commands.commands.length > 0 && (
            <p>
              {leftovers && <b>These may be your only copies. </b>}
              Paste this into the Unraid terminal. It checks every download again,
              shows the list, and deletes nothing until you type DELETE. Deleted
              downloads cannot be recovered.
            </p>
          )}
          {commands.skipped > 0 && (
            <p className="cleanup-warning">
              {downloads(commands.skipped)} left out because qBittorrent changed since the scan.
              Run Scan now to check again.
            </p>
          )}
          {commands.commands.map((command, index) => <CommandBox key={index} command={command} />)}
        </>
      )}
    </>
  );
}

function CleanupResults({ cleanup }: { cleanup: Cleanup }) {
  const safeItems = cleanup.safe_items ?? [];
  const leftoverItems = cleanup.leftover_items ?? [];
  const reviewItems = cleanup.review_items ?? [];
  return (
    <>
      <p>
        <b>{formatBytes(cleanup.safe?.bytes ?? 0)}</b> in {downloads(cleanup.safe?.count ?? 0)} can
        be removed safely.
        {safeItems.length > 0 && " Each one seeded for your minimum time, or is not in any qBittorrent you connected and has not changed for 30 days. Your library has its own separate file for everything in it."}
      </p>
      {cleanup.plex_note && (
        <p className={cleanup.plex === "ready" ? "muted" : "cleanup-warning"}>{cleanup.plex_note}</p>
      )}
      {(cleanup.unavailable_managers?.length ?? 0) > 0 && (
        <p className="cleanup-warning">
          {cleanup.unavailable_managers?.join(", ")} could not be fully read or is turned off, so safe downloads may be missing and leftovers are not listed.
        </p>
      )}
      {cleanup.search_incomplete && (
        <p className="cleanup-warning">The search for qBittorrent&apos;s folders was cut short, so some downloads may be missing.</p>
      )}
      {safeItems.length > 0 && <DownloadPicker items={safeItems} label="Downloads that can be removed" />}
      {leftoverItems.length > 0 && (
        <div className="cleanup-leftovers">
          <h4>Leftovers</h4>
          <p>
            <b>{formatBytes(cleanup.leftover?.bytes ?? 0)}</b> in {downloads(cleanup.leftover?.count ?? 0)} that
            no connected qBittorrent, Sonarr or Radarr knows about.
          </p>
          <p className="cleanup-warning">
            Each one may be your only copy, including anything you downloaded by hand, or still be used by an app that is not connected here. Select only what you no longer want.
          </p>
          <DownloadPicker items={leftoverItems} label="Leftover downloads" leftovers />
        </div>
      )}
      {(cleanup.review?.count ?? 0) > 0 && (
        <details className="cleanup-review">
          <summary>
            {formatBytes(cleanup.review?.bytes ?? 0)} in {downloads(cleanup.review?.count ?? 0)} not proven safe
          </summary>
          <h4>Main reason</h4>
          <ul className="usage-list">
            {(cleanup.review_reasons ?? []).map((row) => (
              <li key={row.reason}>
                <span>{row.reason}<small>{downloads(row.count)}</small></span>
                <b>{formatBytes(row.bytes)}</b>
              </li>
            ))}
          </ul>
          <h4>Largest downloads to review</h4>
          <ul className="usage-list">
            {reviewItems.map((item) => (
              <li key={item.id}>
                <span>
                  {item.name}
                  <small>{details(item)}</small>
                  {item.reasons.map((reason) => <small key={reason}>{reason}</small>)}
                </span>
                <b>{formatBytes(item.reclaimable_bytes)}</b>
              </li>
            ))}
          </ul>
        </details>
      )}
      {(cleanup.unmatched_torrents ?? 0) > 0 && (
        <p className="muted">
          {cleanup.unmatched_torrents?.toLocaleString()} torrents could not be matched to a folder on disk and were not judged.
        </p>
      )}
      {cleanup.truncated && <p className="muted">There were too many downloads to list them all.</p>}
    </>
  );
}

export default function DownloadCleanup() {
  const { data: cleanup, error, stale, lastUpdatedAt, refresh } = useLiveQuery<Cleanup>(
    "/api/storage/downloads",
    SLOW_REFRESH_INTERVAL_MS,
  );
  return (
    <Card className="usage-card cleanup-card" aria-labelledby="cleanup-heading">
      <h3 id="cleanup-heading">Downloads you can remove</h3>
      {error && (
        <div className="form-error" role="alert">
          {error} <button type="button" className="secondary" onClick={refresh}>Retry</button>
        </div>
      )}
      <StaleNotice stale={stale} lastUpdatedAt={lastUpdatedAt} onRetry={refresh} />
      {!cleanup && !error && <Empty>Loading downloads…</Empty>}
      {cleanup && (cleanup.status === "ready" ? <CleanupResults cleanup={cleanup} /> : (
        <>
          <p>{cleanup.guidance}</p>
          <Link className="secondary link-button" to="/settings#integrations">Integration settings</Link>
        </>
      ))}
    </Card>
  );
}
