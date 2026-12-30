import { useEffect, useState, type CSSProperties } from "react";
import { ChevronDown, ChevronRight, TriangleAlert } from "lucide-react";
import { Link } from "react-router-dom";
import { formatBytes } from "../api";
import type { Disk } from "../types";
import { Card, PageHeader, StaleNotice, Status } from "../components/UI";
import {
  SLOW_REFRESH_INTERVAL_MS,
  useLiveQuery,
} from "../hooks/useLiveQuery";
import { formatDateTime, formatPowerOnAge } from "../timeFormat";
import { useTimeZone } from "../timeZoneContext";
import { attentionReason, groupDisks, isHealthy } from "./diskGroups";

const countLabel = (count: number) => `${count} ${count === 1 ? "device" : "devices"}`;

function DiskSummary({ disks }: { disks: Disk[] }) {
  const attention = disks.filter(attentionReason).length;
  const healthy = disks.filter((disk) => isHealthy(disk) && !attentionReason(disk)).length;
  const hottest = disks.reduce<Disk | undefined>(
    (top, disk) =>
      disk.temperature_c != null && disk.temperature_c > (top?.temperature_c ?? -Infinity) ? disk : top,
    undefined,
  );
  return (
    <Card className="disk-summary" aria-label="Disk summary">
      <div>
        <span>Healthy</span>
        <strong>{healthy} of {disks.length}</strong>
      </div>
      <div className={attention ? "warning-text" : undefined}>
        <span>Needs attention</span>
        <strong>{attention}</strong>
      </div>
      <div>
        <span>Hottest</span>
        <strong>
          {hottest ? `${hottest.temperature_c}° · ${hottest.name}` : "—"}
        </strong>
      </div>
    </Card>
  );
}

const OPEN_GROUPS_KEY = "serversense:open-disk-groups";

function readOpenGroups(): string[] {
  try {
    const saved: unknown = JSON.parse(window.localStorage.getItem(OPEN_GROUPS_KEY) ?? "[]");
    return Array.isArray(saved) ? saved.filter((key) => typeof key === "string") : [];
  } catch {
    return [];
  }
}

/** A closed group is a stacked deck; opening it slides its drives out from underneath. */
function DiskDeck({
  id,
  label,
  disks,
  open,
  onToggle,
}: {
  id: string;
  label: string;
  disks: Disk[];
  open: boolean;
  onToggle: () => void;
}) {
  const attention = disks.filter(attentionReason).length;
  const healthy = disks.every(isHealthy);
  const temperatures = disks.flatMap((disk) => disk.temperature_c ?? []);
  // Only array disks add up: a pool's members can mirror each other.
  const data = disks.filter((disk) => disk.role === "data");
  const total = data.reduce((sum, disk) => sum + disk.total_bytes, 0);
  const used = data.reduce((sum, disk) => sum + disk.used_bytes, 0);
  const facts = [
    countLabel(disks.length),
    ...(temperatures.length ? [`up to ${Math.max(...temperatures)}°C`] : []),
  ];
  return (
    <section
      className={`deck ${open ? "open" : ""} ${disks.length > 1 ? "stacked" : ""}`}
      aria-labelledby={`disk-group-${id}`}
    >
      <div className="deck-top">
        <div className="deck-title">
          <h2 id={`disk-group-${id}`}>
            <button
              type="button"
              aria-expanded={open}
              aria-controls={`disk-deck-${id}`}
              onClick={onToggle}
            >
              {label}
            </button>
          </h2>
          <small>{facts.join(" · ")}</small>
        </div>
        {total > 0 && (
          <div className="deck-used">
            <span className="bar" aria-hidden="true">
              <i style={{ width: `${(used / total) * 100}%` }} />
            </span>
            <small>
              {formatBytes(used, 1)} of {formatBytes(total, 0)} used
            </small>
          </div>
        )}
        {attention > 0 ? (
          <span className="status warn"><i />{attention} to check</span>
        ) : healthy ? (
          <span className="status good"><i />All healthy</span>
        ) : (
          <span className="status neutral"><i />No faults</span>
        )}
        <ChevronDown size={18} aria-hidden="true" />
      </div>
      <div className="deck-cards" id={`disk-deck-${id}`} inert={!open}>
        <ul className="disk-lines">
          {disks.map((disk, index) => (
            <li key={disk.id} style={{ "--card": index, zIndex: disks.length - index } as CSSProperties}>
              <DiskLine disk={disk} />
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}

function DiskLine({ disk, note }: { disk: Disk; note?: string }) {
  const percent = disk.total_bytes ? (disk.used_bytes / disk.total_bytes) * 100 : 0;
  const hours = disk.smart_attributes.power_on_hours;
  const age = formatPowerOnAge(hours);
  return (
    <Link className="disk-line" to={`/disks/${encodeURIComponent(disk.id)}`}>
      <span className="disk-line-name">
        <b>{disk.name}</b>
        <small className={note ? "warning-text" : undefined}>{note ?? disk.model}</small>
      </span>
      {disk.role === "parity" ? (
        <span className="disk-line-used parity">
          {formatBytes(disk.total_bytes, 0)} · protects the array
        </span>
      ) : (
        <span className="disk-line-used">
          <span className="bar" aria-hidden="true">
            <i style={{ width: `${percent}%` }} />
          </span>
          <span className="disk-line-size">
            <b>{percent.toFixed(0)}%</b>
            <small>
              {formatBytes(disk.used_bytes, 1)} of {formatBytes(disk.total_bytes, 0)}
            </small>
          </span>
        </span>
      )}
      <span className="disk-line-temp">
        <span className="sr-only">Temperature </span>
        {disk.temperature_c != null ? `${disk.temperature_c}°C` : "—"}
      </span>
      <span
        className="disk-line-hours"
        title={hours != null ? `${hours.toLocaleString()} power-on hours` : undefined}
      >
        <span className="sr-only">Power-on time </span>
        {age ? `${age} on` : "—"}
      </span>
      <Status value={disk.smart_status} />
      <ChevronRight size={16} aria-hidden="true" />
    </Link>
  );
}

export default function DisksPage() {
  const { timeZone } = useTimeZone();
  const { data: disks, error, stale, lastUpdatedAt, refresh } = useLiveQuery<Disk[]>(
    "/api/disks",
    SLOW_REFRESH_INTERVAL_MS,
  );
  useEffect(() => {
    if (!disks || disks.length > 0) return;
    const retry = window.setTimeout(refresh, 3_000);
    return () => window.clearTimeout(retry);
  }, [disks, refresh]);
  const [open, setOpen] = useState(readOpenGroups);
  const toggle = (key: string) => {
    const next = open.includes(key) ? open.filter((item) => item !== key) : [...open, key];
    setOpen(next);
    try {
      window.localStorage.setItem(OPEN_GROUPS_KEY, JSON.stringify(next));
    } catch {
      // Storage may be blocked; the choice then lasts until the page closes.
    }
  };
  const loading = disks === undefined;
  const rows = disks ?? [];
  const attention = rows.filter(attentionReason);
  return (
    <div className="page">
      <PageHeader eyebrow="DISK INTELLIGENCE" title="Physical disks">
        <span className="muted">
          {loading
            ? "Loading disk telemetry…"
            : rows.length
              ? `${rows.length} devices observed · sampled ${formatDateTime(rows[0].sampled_at, timeZone)}`
              : "Waiting for the first telemetry sample…"}
        </span>
      </PageHeader>
      {error && (
        <div className="form-error" role="alert">
          {error}{" "}
          <button type="button" className="secondary" onClick={refresh}>
            Retry
          </button>
        </div>
      )}
      <StaleNotice stale={stale} lastUpdatedAt={lastUpdatedAt} onRetry={refresh} />
      {rows.length > 0 && <DiskSummary disks={rows} />}
      {attention.length > 0 && (
        <section className="disk-group attention" aria-labelledby="disk-group-attention">
          <div className="disk-group-head">
            <h2 id="disk-group-attention">
              <TriangleAlert size={16} aria-hidden="true" /> Needs attention
            </h2>
            <span>{countLabel(attention.length)}</span>
          </div>
          <ul className="disk-lines">
            {attention.map((disk) => (
              <li key={disk.id}>
                <DiskLine disk={disk} note={attentionReason(disk)} />
              </li>
            ))}
          </ul>
        </section>
      )}
      {groupDisks(rows).map((group) => (
        <DiskDeck
          key={group.key}
          id={group.key}
          label={group.label}
          disks={group.disks}
          open={open.includes(group.key)}
          onToggle={() => toggle(group.key)}
        />
      ))}
    </div>
  );
}
