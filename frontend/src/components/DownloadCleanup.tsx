import { type FormEvent, memo, useEffect, useRef, useState } from "react";
import { Copy, LoaderCircle, Search, TerminalSquare, Trash2 } from "lucide-react";
import { Link } from "react-router-dom";
import { api, formatBytes } from "../api";
import { nonCredentialInput } from "../autofill";
import { SLOW_REFRESH_INTERVAL_MS, useLiveQuery } from "../hooks/useLiveQuery";
import type { DownloadCleanup as Cleanup, DownloadCommands, DownloadItem, DownloadRemoval } from "../types";
import ProgressBar from "./ProgressBar";
import { Card, Empty, StaleNotice } from "./UI";

const REMOVAL_PATH = "/api/storage/downloads/delete";
const REMOVAL_REFRESH_MS = 2_000;
const DISMISSED_KEY = "serversense:dismissed-removal";
/** Set only while Settings allows deleting. */
type Remover = { running: boolean; start: (ids: string[]) => Promise<void> };
type Group = "safe" | "leftover" | "review";
const GROUPS: { key: Group; label: string }[] = [
  { key: "safe", label: "Safe to remove" },
  { key: "leftover", label: "Leftovers" },
  { key: "review", label: "Not proven safe" },
];
const COMMAND_LABELS = {
  qbittorrent: "Downloads in qBittorrent",
  files: "Downloads not in qBittorrent",
  leftovers: "Leftovers",
};
const NONE = { count: 0, bytes: 0 };
const plural = (value: number, noun: string) =>
  `${value.toLocaleString()} ${noun}${value === 1 ? "" : "s"}`;
const downloads = (value: number) => plural(value, "download");

/** What helps someone recognize a download and judge its age. */
function facts(item: DownloadItem) {
  if (item.in_qbittorrent) {
    return [
      item.seeding_days === null ? "" : `Seeded ${plural(item.seeding_days, "day")}`,
      item.ratio === null ? "" : `Ratio ${item.ratio}`,
    ].filter(Boolean);
  }
  return [
    "Not in qBittorrent",
    item.unchanged_days === undefined ? "" : `Unchanged ${plural(item.unchanged_days, "day")}`,
  ].filter(Boolean);
}

function ItemText({ item, reasons = false }: { item: DownloadItem; reasons?: boolean }) {
  return (
    <>
      <span className="cleanup-name">
        {item.name}
        {item.titles.length > 0 && <small>{item.titles.join(", ")}</small>}
        {reasons && item.reasons.map((reason) => <small key={reason}>{reason}</small>)}
      </span>
      <span className="cleanup-facts">
        {facts(item).map((fact) => <span key={fact}>{fact}</span>)}
      </span>
      <b>{formatBytes(item.reclaimable_bytes)}</b>
    </>
  );
}

const PickerRow = memo(function PickerRow({ item, checked, disabled, onToggle }: {
  item: DownloadItem;
  checked: boolean;
  disabled: boolean;
  onToggle: (id: string) => void;
}) {
  return (
    <li>
      <label className="cleanup-row">
        <input type="checkbox" checked={checked} disabled={disabled} onChange={() => onToggle(item.id)} />
        <ItemText item={item} />
      </label>
    </li>
  );
});

function CommandBox({ command, part }: {
  command: DownloadCommands["commands"][number];
  part: string;
}) {
  const field = useRef<HTMLTextAreaElement>(null);
  const [message, setMessage] = useState("");
  const copy = async () => {
    try {
      // Browsers only offer the clipboard API over HTTPS; most installs use plain HTTP.
      if (navigator.clipboard) await navigator.clipboard.writeText(command.command);
      else {
        field.current?.select();
        if (!document.execCommand("copy")) throw new Error("copy");
      }
      setMessage("Copied");
    } catch {
      field.current?.select();
      setMessage("Press Ctrl+C or Command+C to copy the selected command");
    }
  };
  return (
    <div className="cleanup-command">
      <div className="cleanup-command-head">
        <span>
          <b>{COMMAND_LABELS[command.kind]}{part}</b>
          <small>{downloads(command.count)}, {formatBytes(command.bytes)}</small>
        </span>
        <span className="cleanup-copied" role="status">{message}</span>
        <button type="button" className="secondary" onClick={() => void copy()}>
          <Copy size={16} aria-hidden="true" /> Copy command
        </button>
      </div>
      <textarea
        ref={field}
        readOnly
        rows={4}
        spellCheck={false}
        aria-label={`Command: ${COMMAND_LABELS[command.kind]}${part}`}
        value={command.command}
      />
    </div>
  );
}

function CommandSteps({ result, leftovers }: { result: DownloadCommands; leftovers: boolean }) {
  const { commands, skipped } = result;
  const parts = (kind: string) => commands.filter((command) => command.kind === kind);
  return (
    <div className="cleanup-result">
      {skipped > 0 && (
        <p className="cleanup-warning">
          {downloads(skipped)} left out because qBittorrent changed since the scan. Run Scan now to check again.
        </p>
      )}
      {commands.length > 0 && (
        <>
          <ol>
            <li>Copy the command and paste it into the Unraid terminal.</li>
            <li>Read the list it prints. It checks every download again and skips anything that changed.</li>
            <li>Type DELETE to remove them, or anything else to stop. Deleted downloads cannot be recovered.</li>
          </ol>
          {leftovers && <p className="cleanup-warning">These may be your only copies.</p>}
          {commands.length > 1 && <p>There are {commands.length} commands. Let each one finish before you paste the next.</p>}
          {commands.map((command, index) => {
            const same = parts(command.kind);
            const part = same.length > 1 ? `, part ${same.indexOf(command) + 1} of ${same.length}` : "";
            return <CommandBox key={index} command={command} part={part} />;
          })}
        </>
      )}
    </div>
  );
}

function ConfirmDelete({ count, bytes, leftovers, onCancel, onConfirm }: {
  count: number;
  bytes: number;
  leftovers: boolean;
  onCancel: () => void;
  onConfirm: () => Promise<void>;
}) {
  const [typed, setTyped] = useState("");
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState("");
  const confirm = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setStarting(true);
    setError("");
    try {
      await onConfirm();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Deleting could not start.");
      setStarting(false);
    }
  };
  return (
    <form {...nonCredentialInput} className="cleanup-confirm" onSubmit={(event) => void confirm(event)}>
      <h3>Delete {downloads(count)}?</h3>
      <p>
        This frees about {formatBytes(bytes)}. Deleted downloads cannot be recovered. Each one is
        checked again first, and skipped if anything changed since the scan.
      </p>
      {leftovers && <p className="cleanup-warning">These may be your only copies.</p>}
      <label>
        Type DELETE to confirm
        <input
          {...nonCredentialInput}
          autoFocus
          value={typed}
          disabled={starting}
          onChange={(event) => setTyped(event.target.value)}
        />
      </label>
      <div>
        <button type="submit" className="secondary danger" disabled={starting || typed !== "DELETE"}>
          {starting
            ? <LoaderCircle className="spin" size={16} aria-hidden="true" />
            : <Trash2 size={16} aria-hidden="true" />}
          {starting ? "Checking qBittorrent…" : `Delete ${downloads(count)}`}
        </button>
        <button type="button" className="secondary" disabled={starting} onClick={onCancel}>Keep them</button>
      </div>
      {error && <div className="form-error" role="alert">{error}</div>}
    </form>
  );
}

function RemovalStatus({ removal, onStop, onDismiss }: {
  removal: DownloadRemoval;
  onStop: () => Promise<void>;
  onDismiss: () => void;
}) {
  const [stopping, setStopping] = useState(false);
  const { total = 0, done = 0, removed = 0, skipped_count: skippedCount = 0, skipped = [] } = removal;
  if (removal.state === "running") {
    return (
      <Card className="usage-card removal">
        <ProgressBar
          name="Deleting downloads"
          label={removal.current ? `Deleting ${removal.current}` : "Deleting downloads"}
          percent={total ? Math.floor((done / total) * 100) : null}
          detail={`${done.toLocaleString()} of ${downloads(total)} done, ${formatBytes(removal.removed_bytes ?? 0)} freed.${skippedCount ? ` ${skippedCount.toLocaleString()} skipped.` : ""} You can leave this page.`}
        />
        <button
          type="button"
          className="secondary"
          disabled={stopping}
          onClick={() => {
            setStopping(true);
            void onStop().catch(() => setStopping(false));
          }}
        >
          {stopping ? "Stopping after this one…" : "Stop"}
        </button>
      </Card>
    );
  }
  return (
    <Card className="usage-card removal">
      <p role="status">
        {removal.interrupted ? removal.stopped : (
          <>
            <b>{downloads(removed)} deleted, {formatBytes(removal.removed_bytes ?? 0)} freed.</b>
            {removal.stopped && ` ${removal.stopped} ${downloads(total - done)} not reached.`}
          </>
        )}
      </p>
      {skippedCount > 0 && (
        <details>
          <summary>{downloads(skippedCount)} skipped</summary>
          <ul className="usage-list">
            {skipped.map((item, index) => (
              <li key={index}><span>{item.name}<small>{item.reason}</small></span></li>
            ))}
          </ul>
          {skipped.length < skippedCount && <p>Showing the first {skipped.length}.</p>}
        </details>
      )}
      <button type="button" className="secondary" onClick={onDismiss}>Dismiss</button>
    </Card>
  );
}

function DownloadPicker({ items, label, remover, leftovers = false }: {
  items: DownloadItem[];
  label: string;
  remover?: Remover;
  leftovers?: boolean;
}) {
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [filter, setFilter] = useState("");
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<DownloadCommands & { key: string }>();
  // The confirmation belongs to exactly the downloads it was opened for.
  const [confirming, setConfirming] = useState<string>();
  const busy = creating || Boolean(remover?.running);
  const words = filter.toLowerCase().split(/\s+/).filter(Boolean);
  const shown = words.length === 0 ? items : items.filter((item) => {
    // Release names use dots where people type spaces, so each word is matched on its own.
    const text = `${item.name} ${item.titles.join(" ")}`.toLowerCase();
    return words.every((word) => text.includes(word));
  });
  // A refresh can withdraw a download, so only items still listed count.
  const chosen = items.filter((item) => selected.has(item.id));
  const chosenKey = chosen.map((item) => item.id).join(",");
  const chosenBytes = chosen.reduce((sum, item) => sum + item.reclaimable_bytes, 0);
  const shownChosen = shown.filter((item) => selected.has(item.id)).length;
  const hiddenChosen = chosen.length - shownChosen;
  const allShown = shown.length > 0 && shownChosen === shown.length;
  const [toggle] = useState(() => (id: string) => {
    setError("");
    setSelected((current) => {
      const next = new Set(current);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  });
  const toggleShown = () => {
    setError("");
    const next = new Set(chosen.map((item) => item.id));
    shown.forEach((item) => (allShown ? next.delete(item.id) : next.add(item.id)));
    setSelected(next);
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
      <div className="cleanup-list">
        <div className="cleanup-list-head">
          <label>
            <input
              type="checkbox"
              checked={allShown}
              disabled={busy || shown.length === 0}
              ref={(node) => {
                if (node) node.indeterminate = shownChosen > 0 && !allShown;
              }}
              onChange={toggleShown}
            />
            {words.length > 0 ? `Select ${shown.length.toLocaleString()} matching` : `Select all ${items.length.toLocaleString()}`}
          </label>
          <span className="cleanup-filter">
            <Search size={16} aria-hidden="true" />
            <input
              {...nonCredentialInput}
              type="search"
              aria-label={`Filter ${label.toLowerCase()}`}
              placeholder="Filter by name"
              value={filter}
              onChange={(event) => setFilter(event.target.value)}
            />
          </span>
        </div>
        {shown.length > 0 ? (
          <ul aria-label={label} tabIndex={0}>
            {shown.map((item) => (
              <PickerRow
                key={item.id}
                item={item}
                checked={selected.has(item.id)}
                disabled={busy}
                onToggle={toggle}
              />
            ))}
          </ul>
        ) : <Empty>No download matches “{filter.trim()}”.</Empty>}
        <div className="cleanup-bar">
          <span role="status">
            {chosen.length > 0
              ? <><b>{formatBytes(chosenBytes)}</b> in {downloads(chosen.length)} selected{hiddenChosen > 0 && `, ${hiddenChosen.toLocaleString()} hidden by the filter`}</>
              : "Nothing selected"}
          </span>
          {chosen.length > 0 && (
            <button type="button" className="secondary" disabled={busy} onClick={() => setSelected(new Set())}>
              Clear
            </button>
          )}
          <button type="button" className={remover ? "secondary" : "primary"} disabled={busy || !chosen.length} onClick={() => void create()}>
            {creating
              ? <LoaderCircle className="spin" size={16} aria-hidden="true" />
              : <TerminalSquare size={16} aria-hidden="true" />}
            {creating ? "Checking qBittorrent…" : "Create delete command"}
          </button>
          {remover && (
            <button
              type="button"
              className="secondary danger"
              disabled={busy || !chosen.length}
              onClick={() => {
                setError("");
                setResult(undefined);
                setConfirming(chosenKey);
              }}
            >
              <Trash2 size={16} aria-hidden="true" /> Delete selected
            </button>
          )}
        </div>
      </div>
      {remover && !busy && chosen.length > 0 && confirming === chosenKey && (
        <ConfirmDelete
          count={chosen.length}
          bytes={chosenBytes}
          leftovers={leftovers}
          onCancel={() => setConfirming(undefined)}
          onConfirm={async () => {
            await remover.start(chosen.map((item) => item.id));
            setConfirming(undefined);
          }}
        />
      )}
      {error && <div className="form-error" role="alert">{error}</div>}
      {result?.key === chosenKey && <CommandSteps result={result} leftovers={leftovers} />}
    </>
  );
}

function ReviewList({ cleanup }: { cleanup: Cleanup }) {
  const items = cleanup.review_items ?? [];
  const total = cleanup.review?.count ?? 0;
  return (
    <>
      <h3>Why they are held back</h3>
      <ul className="usage-list">
        {(cleanup.review_reasons ?? []).map((row) => (
          <li key={row.reason}>
            <span>{row.reason}<small>{downloads(row.count)}</small></span>
            <b>{formatBytes(row.bytes)}</b>
          </li>
        ))}
      </ul>
      <h3>{items.length < total ? `Largest ${items.length} of ${downloads(total)}` : "Downloads"}</h3>
      <div className="cleanup-list">
        <ul aria-label="Downloads not proven safe" tabIndex={0}>
          {items.map((item) => (
            <li key={item.id}><div className="cleanup-row"><ItemText item={item} reasons /></div></li>
          ))}
        </ul>
      </div>
    </>
  );
}

function CleanupResults({ cleanup, remover }: { cleanup: Cleanup; remover?: Remover }) {
  const [picked, setPicked] = useState<Group>();
  const totals = {
    safe: cleanup.safe ?? NONE,
    leftover: cleanup.leftover ?? NONE,
    review: cleanup.review ?? NONE,
  };
  const everything = totals.safe.bytes + totals.leftover.bytes + totals.review.bytes;
  const active = picked ?? GROUPS.find(({ key }) => totals[key].count > 0)?.key ?? "safe";
  const safeItems = cleanup.safe_items ?? [];
  const leftoverItems = cleanup.leftover_items ?? [];
  const untracked = cleanup.not_in_qbittorrent ?? NONE;
  const notes = [
    (cleanup.unavailable_managers?.length ?? 0) > 0 &&
      `${cleanup.unavailable_managers?.join(", ")} could not be fully read or is turned off, so safe downloads may be missing and leftovers are not listed.`,
    cleanup.search_incomplete &&
      "The search for qBittorrent's folders was cut short, so some downloads may be missing.",
    cleanup.plex !== "ready" && cleanup.plex_note,
  ].filter(Boolean);
  if (everything === 0) {
    return (
      <Card className="usage-card">
        {notes.map((note) => <p key={String(note)} className="cleanup-warning">{note}</p>)}
        <p>No finished download is taking space of its own. Files hardlinked into your library do not count.</p>
      </Card>
    );
  }
  return (
    <Card className="cleanup-card">
      <div className="cleanup-split" aria-hidden="true">
        {GROUPS.map(({ key }) => totals[key].bytes > 0 && (
          <i key={key} className={key} style={{ flexGrow: totals[key].bytes / everything }} />
        ))}
      </div>
      <div className="cleanup-tabs" role="group" aria-label="Show downloads">
        {GROUPS.map(({ key, label }) => (
          <button key={key} type="button" className={key} aria-pressed={active === key} onClick={() => setPicked(key)}>
            <span>{label}</span>
            <strong>{formatBytes(totals[key].bytes)}</strong>
            <small>{downloads(totals[key].count)}</small>
          </button>
        ))}
      </div>
      <div className="cleanup-body">
        {notes.map((note) => <p key={String(note)} className="cleanup-warning">{note}</p>)}
        {/* Both pickers stay mounted, so switching lists never loses a selection. */}
        <div hidden={active !== "safe"}>
          {safeItems.length > 0 ? (
            <>
              <p>
                Your library has its own copy of everything in these. Each one has seeded for your
                minimum time, or is not in qBittorrent and has not changed for 30 days.
              </p>
              <DownloadPicker items={safeItems} label="Downloads that can be removed" remover={remover} />
            </>
          ) : <p>No download could be proven safe. Not proven safe shows what is holding them back.</p>}
        </div>
        <div hidden={active !== "leftover"}>
          {leftoverItems.length > 0 ? (
            <>
              <p>No connected qBittorrent, Sonarr or Radarr knows about these.</p>
              <p className="cleanup-warning">
                Each one may be your only copy, or still be used by an app that is not connected here.
                Look through the list before you select all of them.
              </p>
              <DownloadPicker items={leftoverItems} label="Leftover downloads" remover={remover} leftovers />
            </>
          ) : <p>No leftovers were found.</p>}
        </div>
        <div hidden={active !== "review"}>
          {totals.review.count > 0
            ? <ReviewList cleanup={cleanup} />
            : <p>Nothing is held back.</p>}
        </div>
        <div className="cleanup-foot">
          {untracked.count > 0 && (
            <p>{formatBytes(untracked.bytes)} in {downloads(untracked.count)} is no longer in qBittorrent.</p>
          )}
          {(cleanup.unmatched_torrents ?? 0) > 0 && (
            <p>{plural(cleanup.unmatched_torrents ?? 0, "torrent")} could not be matched to a folder on disk, so they are not listed.</p>
          )}
          {cleanup.plex === "ready" && cleanup.plex_note && <p>{cleanup.plex_note}</p>}
          {cleanup.truncated && <p>There were too many downloads to list them all.</p>}
        </div>
      </div>
    </Card>
  );
}

/** Follows a removal, including one started earlier or from another browser. */
function CleanupWithRemoval({ cleanup, onFinished }: { cleanup: Cleanup; onFinished: () => void }) {
  const [following, setFollowing] = useState(false);
  const [dismissed, setDismissed] = useState(() => window.localStorage.getItem(DISMISSED_KEY));
  const { data: removal, setData } = useLiveQuery<DownloadRemoval>(
    REMOVAL_PATH,
    following ? REMOVAL_REFRESH_MS : SLOW_REFRESH_INTERVAL_MS,
  );
  const running = removal?.state === "running";
  if (running !== following) setFollowing(running);
  useEffect(() => {
    // When it ends, what was removed has left the list.
    if (running) return onFinished;
  }, [running, onFinished]);
  const send = async (path: string, body?: object) => {
    const next = await api<DownloadRemoval>(path, {
      method: "POST",
      ...(body && { body: JSON.stringify(body) }),
    });
    setData(next);
    if (next.state === "finished") onFinished();
  };
  const remover = {
    running,
    start: (ids: string[]) => send(REMOVAL_PATH, { ids, confirmation: "DELETE" }),
  };
  const finished = removal?.state === "finished" && removal.finished_at !== dismissed;
  return (
    <>
      {removal && (running || finished) && (
        <RemovalStatus
          key={removal.state}
          removal={removal}
          onStop={() => send(`${REMOVAL_PATH}/stop`)}
          onDismiss={() => {
            const key = removal.finished_at ?? "";
            window.localStorage.setItem(DISMISSED_KEY, key);
            setDismissed(key);
          }}
        />
      )}
      <CleanupResults cleanup={cleanup} remover={cleanup.delete_allowed ? remover : undefined} />
    </>
  );
}

export default function DownloadCleanup({ scannedAt }: { scannedAt?: string | null }) {
  const { data: cleanup, error, stale, lastUpdatedAt, refresh } = useLiveQuery<Cleanup>(
    "/api/storage/downloads",
    SLOW_REFRESH_INTERVAL_MS,
  );
  const [seenScan, setSeenScan] = useState(scannedAt);
  if (seenScan !== scannedAt) {
    // A scan just finished, so its list replaces this one without waiting for the next refresh.
    setSeenScan(scannedAt);
    refresh();
  }
  return (
    <section className="usage-section" aria-labelledby="cleanup-heading">
      <div className="section-heading">
        <span className="eyebrow">DOWNLOAD CLEANUP</span>
        <h2 id="cleanup-heading">Downloads you can remove</h2>
      </div>
      {error && (
        <div className="form-error" role="alert">
          {error} <button type="button" className="secondary" onClick={refresh}>Retry</button>
        </div>
      )}
      <StaleNotice stale={stale} lastUpdatedAt={lastUpdatedAt} onRetry={refresh} />
      {!cleanup && !error && <Card><Empty>Loading downloads…</Empty></Card>}
      {cleanup && (cleanup.status === "ready" ? <CleanupWithRemoval cleanup={cleanup} onFinished={refresh} /> : (
        <Card className="usage-card">
          <p>{cleanup.guidance}</p>
          <Link className="secondary link-button" to="/settings#integrations">Integration settings</Link>
        </Card>
      ))}
    </section>
  );
}
