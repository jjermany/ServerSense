import { Fragment, useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import { Link } from "react-router-dom";
import { formatBytes } from "../api";
import { LIVE_REFRESH_INTERVAL_MS, SLOW_REFRESH_INTERVAL_MS, useLiveQuery } from "../hooks/useLiveQuery";
import { formatDateTime } from "../timeFormat";
import { useTimeZone } from "../timeZoneContext";
import type { ShareFileCategory, ShareUsage, ShareUsageResults, ShareUsageRow } from "../types";
import DownloadCleanup from "./DownloadCleanup";
import ScanProgressBar from "./ScanProgressBar";
import { Card, Empty, StaleNotice } from "./UI";

const INITIAL_SHARES = 15;
const MAX_EXAMPLES = 5;
const CATEGORY_LABELS: Record<ShareFileCategory, string> = {
  video: "Video",
  audio: "Audio",
  image: "Images",
  archive: "Archives",
  disk_image: "Disk images",
  other: "Other",
};
// The evidence note is shared with SENSE and names API fields; show the on-page labels instead.
const NOTE_LABELS: [string, string][] = [
  ["counted_elsewhere_bytes", "“Also linked elsewhere”"],
  ["single_link_bytes", "“Not hardlinked”"],
  ["possible_duplicates", "“Possible duplicate copies”"],
  ["array_unaccounted_bytes", "“Not accounted for”"],
];
const readableNote = (note: string) =>
  NOTE_LABELS.reduce((text, [field, label]) => text.replaceAll(field, label), note);
const count = (value: number, noun: string) =>
  `${value.toLocaleString()} ${noun}${value === 1 ? "" : "s"}`;
const hasResults = (usage: ShareUsage): usage is ShareUsage & ShareUsageResults =>
  usage.shares !== undefined;

function ShareRow({
  share,
  largest,
  detailId,
  splitPools,
}: {
  share: ShareUsageRow;
  largest: number;
  detailId: string;
  splitPools: boolean;
}) {
  const [open, setOpen] = useState(false);
  const width = largest > 0 ? Math.min((share.bytes / largest) * 100, 100) : 0;
  return (
    <Fragment>
      <div className="table-row" role="row">
        <span className="usage-share" role="cell">
          <button
            type="button"
            aria-expanded={open}
            aria-controls={open ? detailId : undefined}
            onClick={() => setOpen(!open)}
          >
            {open ? <ChevronDown size={16} aria-hidden="true" /> : <ChevronRight size={16} aria-hidden="true" />}
            <b>{share.name}</b>
          </button>
        </span>
        <span role="cell" data-label="Size">
          <span className="usage-size">
            {formatBytes(share.bytes)}
            <span className="bar" aria-hidden="true"><i style={{ width: `${width}%` }} /></span>
          </span>
        </span>
        <span role="cell" data-label="Files">{share.file_count.toLocaleString()}</span>
        <span role="cell" data-label="Not hardlinked">{formatBytes(share.single_link_bytes)}</span>
        <span role="cell" data-label="Also linked elsewhere">{formatBytes(share.counted_elsewhere_bytes)}</span>
      </div>
      {open && (
        <div className="usage-detail" role="row" id={detailId}>
          <div role="cell" aria-colspan={5}>
            {splitPools && (
              <p className="muted">
                {formatBytes(share.array_bytes)} on array disks · {formatBytes(share.pool_bytes)} on pools
              </p>
            )}
            <div className="usage-columns">
              <div>
                <h3>Top folders</h3>
                {share.folders.length > 0 ? (
                  <ul className="usage-list">
                    {share.folders.map((folder) => (
                      <li key={folder.name}>
                        <span>{folder.name}<small>{count(folder.file_count, "file")}</small></span>
                        <b>{formatBytes(folder.bytes)}</b>
                      </li>
                    ))}
                  </ul>
                ) : <p className="muted">No folders were measured.</p>}
                {share.folders_truncated && (
                  <p className="muted">Showing the largest of {count(share.folder_count, "folder")}.</p>
                )}
              </div>
              <div>
                <h3>File types</h3>
                {share.categories.length > 0 ? (
                  <ul className="usage-list">
                    {share.categories.map((item) => (
                      <li key={item.category}>
                        <span>{CATEGORY_LABELS[item.category] ?? item.category}</span>
                        <b>{formatBytes(item.bytes)}</b>
                      </li>
                    ))}
                  </ul>
                ) : <p className="muted">No file types were measured.</p>}
              </div>
            </div>
          </div>
        </div>
      )}
    </Fragment>
  );
}

function UsageResults({ usage }: { usage: ShareUsageResults }) {
  const { timeZone } = useTimeZone();
  const [showAll, setShowAll] = useState(false);
  const shares = showAll ? usage.shares : usage.shares.slice(0, INITIAL_SHARES);
  const largest = Math.max(0, ...usage.shares.map((share) => share.bytes));
  const { hardlinks, possible_duplicates: duplicates } = usage;
  const unaccounted = usage.array_unaccounted_bytes;
  return (
    <>
      <Card className="usage-card">
        <p>
          {usage.captured_at && <>Scanned {formatDateTime(usage.captured_at, timeZone)} · </>}
          <b>{formatBytes(usage.total_bytes, 2)}</b> measured · {count(usage.file_count, "file")}
        </p>
        {usage.array_used_bytes !== undefined && usage.array_bytes !== undefined && unaccounted !== undefined && (
          <p>
            Array disks: {formatBytes(usage.array_bytes, 2)} measured of{" "}
            {formatBytes(usage.array_used_bytes, 2)} used;{" "}
            {unaccounted < 0
              ? "the scan found slightly more than the last array reading"
              : `${formatBytes(unaccounted, 2)} not accounted for`}
          </p>
        )}
        {usage.excluded_shares.length > 0 && (
          <p className="muted">Not scanned: {usage.excluded_shares.join(", ")}.</p>
        )}
        {usage.unreadable_directories > 0 && (
          <p className="muted">{count(usage.unreadable_directories, "folder")} could not be read, so some sizes may be low.</p>
        )}
      </Card>
      <Card className="table-card">
        {usage.shares.length === 0 ? <Empty>The scan found no shares.</Empty> : (
          <div className="data-table usage-table" role="table" aria-label="Space used by share">
            <div className="table-head" role="row">
              <span role="columnheader">Share</span>
              <span role="columnheader">Size</span>
              <span role="columnheader">Files</span>
              <span role="columnheader">Not hardlinked</span>
              <span role="columnheader">Also linked elsewhere</span>
            </div>
            {shares.map((share, index) => (
              <ShareRow
                key={share.name}
                share={share}
                largest={largest}
                detailId={`share-detail-${index}`}
                splitPools={usage.layout === "unraid_disks"}
              />
            ))}
          </div>
        )}
        {usage.shares.length > INITIAL_SHARES && (
          <button type="button" className="secondary usage-toggle" aria-expanded={showAll} onClick={() => setShowAll(!showAll)}>
            {showAll ? `Show first ${INITIAL_SHARES}` : `Show all ${usage.shares.length} shares`}
          </button>
        )}
      </Card>
      <div className="usage-blocks">
        <Card className="usage-card" aria-labelledby="hardlinks-heading">
          <h3 id="hardlinks-heading">Hardlinks</h3>
          <p>
            {hardlinks.extra_link_bytes > 0
              ? <><b>{formatBytes(hardlinks.extra_link_bytes)}</b> saved by hardlinks across {count(hardlinks.linked_file_count, "file")}.</>
              : "No space is being saved by hardlinks."}
          </p>
          {hardlinks.share_pairs.length > 0 && (
            <ul className="usage-list">
              {hardlinks.share_pairs.map((pair) => (
                <li key={pair.shares.join("/")}>
                  <span>{pair.shares.join(" ↔ ")}<small>{count(pair.file_count, "shared file")}</small></span>
                  <b>{formatBytes(pair.shared_bytes)}</b>
                </li>
              ))}
            </ul>
          )}
          {hardlinks.truncated && <p className="muted">There were too many hardlinks to track them all.</p>}
        </Card>
        {duplicates.file_count > 0 && (
          <Card className="usage-card" aria-labelledby="duplicates-heading">
            <h3 id="duplicates-heading">Possible duplicate copies</h3>
            <p>
              Up to <b>{formatBytes(duplicates.extra_bytes)}</b> in {count(duplicates.file_count, "large file")}.
              Sizes match exactly, but contents were not compared.
            </p>
            {duplicates.share_pairs.length > 0 && (
              <ul className="usage-list">
                {duplicates.share_pairs.map((pair) => (
                  <li key={pair.shares.join("/")}>
                    <span>{pair.shares.join(" ↔ ")}<small>{count(pair.size_matches, "matching size")}</small></span>
                    <b>{formatBytes(pair.extra_bytes)}</b>
                  </li>
                ))}
              </ul>
            )}
            {duplicates.examples.length > 0 && (
              <>
                <h4>Examples</h4>
                <ul className="usage-list">
                  {duplicates.examples.slice(0, MAX_EXAMPLES).map((example, index) => (
                    <li key={index}>
                      <span>{example.locations.join(" · ")}</span>
                      <b>{formatBytes(example.file_bytes)}</b>
                    </li>
                  ))}
                </ul>
              </>
            )}
            {duplicates.truncated && <p className="muted">There were too many large files to compare them all.</p>}
          </Card>
        )}
        {usage.largest_files.length > 0 && (
          <Card className="usage-card" aria-labelledby="largest-heading">
            <h3 id="largest-heading">Largest files</h3>
            <ul className="usage-list">
              {usage.largest_files.map((file, index) => (
                <li key={index}>
                  <span>{file.location}<small>{CATEGORY_LABELS[file.category] ?? file.category}</small></span>
                  <b>{formatBytes(file.bytes)}</b>
                </li>
              ))}
            </ul>
            <p className="muted">File names are not listed here.</p>
          </Card>
        )}
      </div>
      {usage.layout_note && <p className="muted">{usage.layout_note}</p>}
      {usage.evidence_note && <p className="muted">{readableNote(usage.evidence_note)}</p>}
    </>
  );
}

export default function StorageUsage() {
  const [following, setFollowing] = useState(false);
  const { data: usage, error, stale, lastUpdatedAt, refresh } = useLiveQuery<ShareUsage>(
    "/api/storage/usage",
    following ? LIVE_REFRESH_INTERVAL_MS : SLOW_REFRESH_INTERVAL_MS,
  );
  const off = usage?.status === "not_configured";
  const running = Boolean(usage?.scan_running_or_queued);
  // Follow a scan closely while it runs, then go back to the slow refresh.
  if (running !== following) setFollowing(running);
  const progress = usage?.scan_progress;
  return (
    <>
    {usage && !off && hasResults(usage) && <DownloadCleanup scannedAt={usage.captured_at} />}
    <section className="usage-section" aria-labelledby="usage-heading">
      <div className="section-heading">
        <span className="eyebrow">SHARE BREAKDOWN</span>
        <h2 id="usage-heading">What is using space</h2>
      </div>
      {error && (
        <div className="form-error" role="alert">
          {error}{" "}
          <button type="button" className="secondary" onClick={refresh}>Retry</button>
        </div>
      )}
      <StaleNotice stale={stale} lastUpdatedAt={lastUpdatedAt} onRetry={refresh} />
      {!usage && !error && <Card><Empty>Loading storage usage…</Empty></Card>}
      {off && (
        <Card className="usage-card">
          <p>
            The storage usage scan is off. Turn it on to see how much space each share and
            folder takes, with hardlinked files counted once.
          </p>
          <Link className="secondary link-button" to="/settings#integrations">Set up storage scan</Link>
        </Card>
      )}
      {usage && !off && (
        <>
          {progress && <Card className="usage-card"><ScanProgressBar progress={progress} /></Card>}
          {usage.failure && (
            <div className="form-error" role="alert">
              Latest scan failed. {usage.failure}
              {usage.failure_share && ` It stopped while scanning ${usage.failure_share}.`}
              {hasResults(usage) && " Showing the previous results."}{" "}
              <Link className="secondary link-button" to="/settings#integrations">Scan settings</Link>
            </div>
          )}
          {hasResults(usage) ? (
            <>
              {running && <p className="muted" role="status">{progress ? "These are the previous results." : "A new scan is running or queued. These are the previous results."}</p>}
              <UsageResults usage={usage} />
            </>
          ) : !progress && (running || !usage.failure) && (
            <Card className="usage-card">
              <p role="status">
                {usage.status === "scanning" ? "Scanning storage now. " : running ? "A scan is queued. " : ""}
                {usage.guidance ?? "No completed scan yet."}
              </p>
            </Card>
          )}
        </>
      )}
    </section>
    </>
  );
}
