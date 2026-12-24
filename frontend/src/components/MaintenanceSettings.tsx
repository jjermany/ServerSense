import { Database, Download, FileText, LoaderCircle, Wrench } from "lucide-react";
import { api } from "../api";
import { ActionFeedback } from "./ActionFeedback";
import SettingLine from "./SettingLine";
import { Card } from "./UI";
import { useActionStatus } from "./useActionStatus";

export default function MaintenanceSettings({ active }: { active: boolean }) {
  const { actions, runAction } = useActionStatus();
  const pending = actions.backup?.phase === "pending";
  const createBackup = () =>
    runAction(
      "backup",
      "Creating backup…",
      () => api<{ filename: string }>("/api/system/backup", { method: "POST" }),
      (result) => `Backup created: ${result.filename}`,
    );
  return (
    <Card className="settings-card" hidden={!active} aria-label="Maintenance settings">
      <span id="advanced" />
      <div className="settings-title with-action">
        <span><Wrench /></span>
        <div>
          <h2>Maintenance &amp; diagnostics</h2>
          <p>Protect your ServerSense data and gather details when something needs fixing.</p>
        </div>
      </div>
      <ul className="settings-rows">
        <SettingLine
          icon={<Database size={18} />}
          name="Database backup"
          detail="Copies settings, history and conversations to the backups folder in /config."
        >
          <button className="secondary" type="button" onClick={() => void createBackup()} disabled={pending}>
            {pending ? <LoaderCircle className="spin" size={16} /> : <Database size={16} />}
            {pending ? "Creating backup…" : "Create backup"}
          </button>
        </SettingLine>
        <SettingLine
          icon={<FileText size={18} />}
          name="Diagnostics"
          detail="A file for troubleshooting, without passwords or keys."
        >
          <a className="secondary link-button" href="/api/system/diagnostics">
            <Download size={16} /> Download diagnostics
          </a>
        </SettingLine>
      </ul>
      <ActionFeedback status={actions.backup} />
    </Card>
  );
}
