import { AlertTriangle, Check, Info, X } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import type { Alert } from "../types";
import { Card, Empty, PageHeader } from "../components/UI";
import { formatDateTime } from "../timeFormat";
import { useTimeZone } from "../timeZoneContext";
import { useLiveQuery } from "../hooks/useLiveQuery";
export default function AlertsPage() {
  const { timeZone } = useTimeZone();
  const { data, error, refresh, setData } = useLiveQuery<Alert[]>("/api/alerts");
  const rows = data ?? [];
  const [pending, setPending] = useState<Set<number>>(() => new Set());
  const [actionError, setActionError] = useState("");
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
  const dismiss = (id: number) =>
    runAction(id, async () => {
      await api(`/api/alerts/${id}/dismiss`, { method: "POST" });
      setData((current) => current?.filter((row) => row.id !== id));
    }, "Could not dismiss the alert. Please retry.");
  return (
    <div className="page">
      <PageHeader eyebrow="EVENTS & NOTIFICATIONS" title="Alerts">
        <Link className="secondary link-button" to="/settings#alerts">
          Alert settings
        </Link>
      </PageHeader>
      {error && <div className="form-error" role="alert">{error} <button type="button" className="secondary" onClick={refresh}>Retry</button></div>}
      {actionError && <div className="form-error" role="alert">{actionError}</div>}
      <Card className="alerts-page">
        {rows.length ? (
          rows.map((row) => (
            <article key={row.id} className={!row.active ? "resolved" : ""}>
              <span className={`alert-icon ${row.severity}`}>
                {row.severity === "info" ? <Info /> : <AlertTriangle />}
              </span>
              <div>
                <span className="eyebrow">{row.type.replaceAll("_", " ")}</span>
                <h3>{row.title}</h3>
                <p>{row.message}</p>
                <small>{formatDateTime(row.created_at, timeZone)}</small>
              </div>
              <div className="alert-actions">
                {row.active && !row.acknowledged_at && (
                  <button className="secondary" disabled={pending.has(row.id)} onClick={() => void ack(row.id)}>
                    <Check size={15} />
                    Acknowledge
                  </button>
                )}
                {row.acknowledged_at && (
                  <small>Acknowledged {formatDateTime(row.acknowledged_at, timeZone)}</small>
                )}
                <button className="secondary" disabled={pending.has(row.id)} onClick={() => void dismiss(row.id)}>
                  <X size={15} />
                  Dismiss
                </button>
              </div>
            </article>
          ))
        ) : (
          <Empty>{data === undefined ? (error ? "Alerts could not be loaded." : "Loading alerts…") : "No alerts have been recorded."}</Empty>
        )}
      </Card>
    </div>
  );
}
