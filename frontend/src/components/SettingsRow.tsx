import type { ReactNode } from "react";
import { ChevronDown } from "lucide-react";

export type RowTone = "good" | "warn" | "neutral";

/** One configured thing as a single line. Its form opens underneath, one at a time. */
export default function SettingsRow({
  id,
  icon,
  tint,
  name,
  detail,
  state,
  tone = "neutral",
  open,
  onToggle,
  children,
}: {
  id: string;
  icon: ReactNode;
  tint?: string;
  name: string;
  detail: string;
  state: string;
  tone?: RowTone;
  open: boolean;
  onToggle: () => void;
  children: ReactNode;
}) {
  return (
    <li className={open ? "settings-row open" : "settings-row"}>
      <button type="button" className="settings-row-head" aria-expanded={open} aria-controls={id} onClick={onToggle}>
        <span className={`settings-row-icon ${tint ?? ""}`} aria-hidden="true">{icon}</span>
        <span className="settings-row-name"><b>{name}</b> <small>{detail}</small></span>{" "}
        <span className={`settings-row-state ${tone}`}>{state}</span>
        <ChevronDown className="settings-row-chevron" size={18} aria-hidden="true" />
      </button>
      {/* Stays mounted while closed, so unsaved input is never lost. */}
      <div className="settings-row-body" id={id} hidden={!open}>{children}</div>
    </li>
  );
}
