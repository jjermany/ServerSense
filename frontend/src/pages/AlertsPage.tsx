import { AlertTriangle, Check, CheckCheck, Info, Undo2, X } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import type { Alert } from "../types";
import { Card, Empty, PageHeader, StaleNotice } from "../components/UI";
import { formatDateTime } from "../timeFormat";
import { useTimeZone } from "../timeZoneContext";
import { useLiveQuery } from "../hooks/useLiveQuery";

type StatusFilter = "all" | "active" | "resolved";
type SeverityFilter = "all" | "critical" | "warning" | "info";

export const UNDO_DISMISS_MS = 8_000;

const statusFilters: Array<[StatusFilter, string]> = [
  ["all", "All"],
  ["active", "Active"],
  ["resolved", "Resolved"],
];

const isActive = (alert: Alert) => alert.active !== false;

export default function AlertsPage() {
  const { timeZone } = useTimeZone();
  const { data, error, stale, lastUpdatedAt, refresh, setData } = useLiveQuery<Alert[]>("/api/alerts");
  const rows = useMemo(() => data ?? [], [data]);
  const [pending, setPending] = useState<Set<number>>(() => new Set());
  const [actionError, setActionError] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [severityFilter, setSeverityFilter] = useState<SeverityFilter>("all");
  const [dismissed, setDismissed] = useState<Alert | null>(null);
  const [acknowledgingAll, setAcknowledgingAll] = useState(false);

  useEffect(() => {
    if (!dismissed || pending.has(dismissed.id)) return;
    const timer = window.setTimeout(() => setDismissed(null), UNDO_DISMISS_MS);
    return () => window.clearTimeout(timer);
  }, [dismissed, pending]);

  const counts = useMemo(
    () => ({
      all: rows.length,
      active: rows.filter(isActive).length,
      resolved: rows.filter((row) => !isActive(row)).length,
    }),
    [rows],
  );
  const unacknowledged = rows.filter((row) => isActive(row) && !row.acknowledged_at).length;
  const visible = rows.filter(
    (row) =>
      (statusFilter === "all" || (statusFilter === "active") === isActive(row)) &&
      (severityFilter === "all" || row.severity === severityFilter),
  );

  const runAction = async (id: number, action: () => Promise<void>, failure: string) => {
    setPending((current) => new Set(current).add(id));
    setActionError("");
    try {
      await action();
    } catch (reason) {
      setActionError(reason instanceof Error && reason.message ? reason.message : failure);
    } finally {
      setPending((current) => {
        const next = new Set(current);
        next.delete(id);
        return next;
      });
    }
  };
  const ack = (id: number) =>
    runAction(id, async () => {
      await api(`/api/alerts/${id}/acknowledge`, { method: "POST" });
      refresh();
    }, "Could not acknowledge the alert. Please retry.");
  const dismiss = (alert: Alert) =>
    runAction(alert.id, async () => {
      await api(`/api/alerts/${alert.id}/dismiss`, { method: "POST" });
      setData((current) => current?.filter((row) => row.id !== alert.id));
      setDismissed(alert);
    }, "Could not dismiss the alert. Please retry.");
  const undoDismiss = async () => {
    const alert = dismissed;
    if (!alert) return;
    await runAction(alert.id, async () => {
      await api(`/api/alerts/${alert.id}/restore`, { method: "POST" });
      setDismissed(null);
      refresh();
    }, "Could not restore the alert. Please retry.");
  };
  const acknowledgeAll = async () => {
    setAcknowledgingAll(true);
    setActionError("");
    try {
      await api("/api/alerts/acknowledge-all", { method: "POST" });
      refresh();
    } catch (reason) {
      setActionError(
        reason instanceof Error && reason.message
          ? reason.message
          : "Could not acknowledge alerts. Please retry.",
      );
    } finally {
      setAcknowledgingAll(false);
    }
  };

  const emptyMessage =
    data === undefined
      ? error
        ? "Alerts could not be loaded."
        : "Loading alerts…"
      : rows.length === 0
        ? "No alerts have been recorded."
        : "No alerts match these filters.";

  return (
    <div className="page">
      <PageHeader eyebrow="EVENTS & NOTIFICATIONS" title="Alerts">
        <div className="page-header-actions">
        {unacknowledged > 1 && (
          <button
            type="button"
            className="secondary"
            disabled={acknowledgingAll}
            onClick={() => void acknowledgeAll()}
          >
            <CheckCheck size={15} />
            {acknowledgingAll ? "Acknowledging…" : `Acknowledge all (${unacknowledged})`}
          </button>
        )}
        <Link className="secondary link-button" to="/settings#alerts">
          Alert settings
        </Link>
        </div>
      </PageHeader>
      {error && (
        <div className="form-error" role="alert">
          {error}{" "}
          <button type="button" className="secondary" onClick={refresh}>
            Retry
          </button>
        </div>
      )}
      {actionError && (
        <div className="form-error" role="alert">
          {actionError}
        </div>
      )}
      <StaleNotice stale={stale} lastUpdatedAt={lastUpdatedAt} onRetry={refresh} />
      {dismissed && (
        <div className="alert-undo" role="status">
          <span>Alert dismissed: {dismissed.title}</span>
          <button type="button" className="secondary" onClick={() => void undoDismiss()}>
            <Undo2 size={15} />
            Undo
          </button>
        </div>
      )}
      {rows.length > 0 && (
        <div className="alert-filters">
          <div className="range-tabs" role="group" aria-label="Filter alerts by status">
            {statusFilters.map(([value, label]) => (
              <button
                key={value}
                type="button"
                className={statusFilter === value ? "active" : undefined}
                aria-pressed={statusFilter === value}
                onClick={() => setStatusFilter(value)}
              >
                {label} ({counts[value]})
              </button>
            ))}
          </div>
          <label>
            Severity
            <select
              value={severityFilter}
              onChange={(event) => setSeverityFilter(event.target.value as SeverityFilter)}
            >
              <option value="all">All severities</option>
              <option value="critical">Critical</option>
              <option value="warning">Warning</option>
              <option value="info">Info</option>
            </select>
          </label>
        </div>
      )}
      <Card className="alerts-page">
        {visible.length ? (
          visible.map((row) => (
            <article key={row.id} className={!isActive(row) ? "resolved" : ""}>
              <span className={`alert-icon ${row.severity}`}>
                {row.severity === "info" ? <Info /> : <AlertTriangle />}
              </span>
              <div>
                <span className="eyebrow">
                  {row.type.replaceAll("_", " ")}
                  {!isActive(row) && " · resolved"}
                </span>
                <h3>{row.title}</h3>
                <p>{row.message}</p>
                <small>
                  {formatDateTime(row.created_at, timeZone)}
                  {row.resolved_at && <> · Resolved {formatDateTime(row.resolved_at, timeZone)}</>}
                </small>
              </div>
              <div className="alert-actions">
                {isActive(row) && !row.acknowledged_at && (
                  <button
                    className="secondary"
                    disabled={pending.has(row.id)}
                    onClick={() => void ack(row.id)}
                  >
                    <Check size={15} />
                    Acknowledge
                  </button>
                )}
                {row.acknowledged_at && (
                  <small>Acknowledged {formatDateTime(row.acknowledged_at, timeZone)}</small>
                )}
                <button
                  className="secondary"
                  disabled={pending.has(row.id)}
                  onClick={() => void dismiss(row)}
                >
                  <X size={15} />
                  Dismiss
                </button>
              </div>
            </article>
          ))
        ) : (
          <Empty>{emptyMessage}</Empty>
        )}
      </Card>
    </div>
  );
}
