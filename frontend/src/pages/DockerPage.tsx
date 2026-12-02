import { Box } from "lucide-react";
import { formatBytes } from "../api";
import type { Container } from "../types";
import { Card, Empty, PageHeader, StaleNotice, Status } from "../components/UI";
import {
  DOCKER_REFRESH_INTERVAL_MS,
  useLiveQuery,
} from "../hooks/useLiveQuery";
import { formatDateTime, formatTime } from "../timeFormat";
import { useTimeZone } from "../timeZoneContext";
const formatUptime = (seconds: number | null) => {
  if (seconds == null) return "—";
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  return days ? `${days}d ${hours}h` : `${hours}h`;
};
export default function DockerPage() {
  const { timeZone } = useTimeZone();
  const { data, error, stale, lastUpdatedAt, refresh } = useLiveQuery<Container[]>(
    "/api/docker",
    DOCKER_REFRESH_INTERVAL_MS,
  );
  const rows = data ?? [];
  return (
    <div className="page">
      <PageHeader eyebrow="CONTAINER MONITORING" title="Docker">
        <span className="muted">
          {data === undefined ? "Loading containers…" : <>{rows.filter((x) => x.status === "running").length} of {rows.length}{" "}
          online</>}
          {rows[0]?.sampled_at && (
            <> · sampled {formatTime(rows[0].sampled_at, timeZone)}</>
          )}
        </span>
      </PageHeader>
      {error && <div className="form-error" role="alert">{error} <button type="button" className="secondary" onClick={refresh}>Retry</button></div>}
      <StaleNotice stale={stale} lastUpdatedAt={lastUpdatedAt} onRetry={refresh} />
      <Card className="table-card">
        <div className="data-table" role="table" aria-label="Containers">
          <div className="table-head" role="row">
            <span role="columnheader">Container</span>
            <span role="columnheader">Status</span>
            <span role="columnheader">Uptime</span>
            <span role="columnheader">CPU</span>
            <span role="columnheader">Memory</span>
            <span role="columnheader">Restarts</span>
          </div>
          {rows.map((row) => (
            <div className="table-row" role="row" key={row.id}>
              <span className="container-name" role="cell">
                <i aria-hidden="true">
                  <Box size={18} />
                </i>
                <span>
                  <b>{row.name}</b>
                  <small>{row.image}</small>
                  {row.last_state_change && (
                    <small>
                      State changed{" "}
                      {formatDateTime(row.last_state_change, timeZone)}
                    </small>
                  )}
                </span>
              </span>
              <span className="table-status" role="cell" data-label="Status">
                <Status value={row.health ?? row.status} />
              </span>
              <span role="cell" data-label="Uptime">
                {formatUptime(row.uptime_seconds)}
              </span>
              <span role="cell" data-label="CPU">
                {row.cpu_percent != null ? `${row.cpu_percent.toFixed(1)}%` : "—"}
              </span>
              <span role="cell" data-label="Memory">
                {row.memory_bytes ? formatBytes(row.memory_bytes) : "—"}
              </span>
              <span role="cell" data-label="Restarts">
                {row.restart_count}
              </span>
            </div>
          ))}
        </div>
        {rows.length === 0 && (
          <Empty>{data === undefined ? (error ? "Container telemetry could not be loaded." : "Loading container telemetry…") : "No containers were reported in the latest Docker sample."}</Empty>
        )}
      </Card>
      <p className="security-note">
        ServerSense exposes only normalized, read-only container telemetry to
        SENSE. The Docker socket is never available to the model.
      </p>
    </div>
  );
}
