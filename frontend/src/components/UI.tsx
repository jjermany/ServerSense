import type { ComponentPropsWithoutRef, ReactNode } from "react";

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
