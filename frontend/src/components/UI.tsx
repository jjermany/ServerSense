import type { ComponentPropsWithoutRef, ReactNode } from "react";
import { RefreshCw } from "lucide-react";
import { formatChartTime, formatDate, formatDateTime } from "../timeFormat";
import { useTimeZone } from "../timeZoneContext";

export function PageHeader({
  eyebrow,
  title,
  children,
}: {
  eyebrow: string;
  title: string;
  children?: ReactNode;
}) {
  return (
    <div className="page-header">
      <div>
        <span className="eyebrow">{eyebrow}</span>
        <h1>{title}</h1>
      </div>
      {children}
    </div>
  );
}
export function Card({
  children,
  className = "",
  ...props
}: ComponentPropsWithoutRef<"section">) {
  return <section {...props} className={`card ${className}`}>{children}</section>;
}
export function Metric({
  label,
  value,
  detail,
  tone = "neutral",
}: {
  label: string;
  value: string;
  detail?: string;
  tone?: string;
}) {
  return (
    <Card className={`metric ${tone}`}>
      <span>{label}</span>
      <strong>{value}</strong>
      {detail && <small>{detail}</small>}
    </Card>
  );
}
const GOOD_STATES = ["healthy", "running", "started", "passed", "ok", "active"];
const WARN_STATES = ["warning", "unhealthy", "restarting", "paused", "degraded"];
const NEUTRAL_STATES = ["", "unknown", "created", "standby", "spun down", "idle"];
export function Status({ value }: { value: string }) {
  const normalized = (value ?? "").trim().toLowerCase();
  const tone = GOOD_STATES.includes(normalized)
    ? "good"
    : WARN_STATES.includes(normalized)
      ? "warn"
      : NEUTRAL_STATES.includes(normalized)
        ? "neutral"
        : "bad";
  return (
    <span className={`status ${tone}`}>
      <i />
      {value || "Unknown"}
    </span>
  );
}
export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

/** Format a fetch time: clock time for today, full date and time otherwise. */
function formatLastUpdated(
  updatedAt: number,
  timeZone: string,
  now: number = Date.now(),
) {
  const when = new Date(updatedAt);
  return formatDate(when, timeZone) === formatDate(new Date(now), timeZone)
    ? formatChartTime(when, timeZone)
    : formatDateTime(when, timeZone);
}

/**
 * Shown when the latest background refresh failed but older data is still on
 * screen. This reports fetch failure only; source sample times stay with the
 * telemetry they describe.
 */
export function StaleNotice({
  stale,
  lastUpdatedAt,
  onRetry,
}: {
  stale: boolean;
  lastUpdatedAt?: number;
  onRetry: () => void;
}) {
  const { timeZone } = useTimeZone();
  if (!stale) return null;
  return (
    <div className="stale-notice" role="status">
      <span>
        {lastUpdatedAt === undefined
          ? "Updating failed — showing previously loaded data"
          : `Updating failed — showing data from ${formatLastUpdated(lastUpdatedAt, timeZone)}`}
      </span>
      <button type="button" className="secondary" onClick={onRetry}>
        <RefreshCw size={14} aria-hidden="true" />
        Retry
      </button>
    </div>
  );
}
