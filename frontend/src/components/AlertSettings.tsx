import { type FormEvent, useState } from "react";
import { Bell, LoaderCircle, Save } from "lucide-react";
import { api } from "../api";
import { nonCredentialInput } from "../autofill";
import { ActionFeedback } from "./ActionFeedback";
import { type AlertConfig, savedAlertValues } from "./alertConfig";
import SettingLine from "./SettingLine";
import { Card } from "./UI";
import { useActionStatus } from "./useActionStatus";

type Threshold = "free_percent_threshold" | "forecast_days_threshold" | "temperature_c_threshold";
type Notify = Extract<keyof AlertConfig, `notify_${string}`>;
const ALERTS: Array<{
  notify: Notify;
  name: string;
  detail: string;
  threshold?: { key: Threshold; label: string; unit: string; min: number; max: number };
}> = [
  {
    notify: "notify_storage_low",
    name: "Low free storage",
    detail: "When free space falls below this share of capacity.",
    threshold: { key: "free_percent_threshold", label: "Free storage threshold (%)", unit: "%", min: 1, max: 50 },
  },
  {
    notify: "notify_forecast_low",
    name: "Projected storage exhaustion",
    detail: "When the forecast runs out of space within this time.",
    threshold: { key: "forecast_days_threshold", label: "Notify before projected exhaustion (days)", unit: "days", min: 1, max: 3650 },
  },
  {
    notify: "notify_disk_temperature",
    name: "High disk temperature",
    detail: "When a disk reaches this temperature.",
    threshold: { key: "temperature_c_threshold", label: "Disk temperature (°C)", unit: "°C", min: 30, max: 90 },
  },
  { notify: "notify_disk_smart", name: "SMART warnings and failures", detail: "When a disk reports a health problem." },
  { notify: "notify_container_stopped", name: "Containers stopped over 10 minutes", detail: "Short restarts are ignored." },
  { notify: "notify_ai_errors", name: "AI errors", detail: "When a dashboard summary cannot be written." },
  { notify: "notify_sense_jobs", name: "Long-running SENSE job results", detail: "When a long answer finishes while you are away." },
];

export default function AlertSettings({
  config,
  onConfigChange,
  active,
}: {
  config: AlertConfig;
  onConfigChange: (config: AlertConfig) => void;
  active: boolean;
}) {
  const { actions, runAction } = useActionStatus();
  const [changed, setChanged] = useState(false);
  const saving = actions.save?.phase === "pending";
  const save = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const values = Object.fromEntries(
      ALERTS.flatMap(({ notify, threshold }): Array<[string, number | boolean]> => [
        [notify, form.get(notify) === "on"],
        ...(threshold ? [[threshold.key, Number(form.get(threshold.key))] as [string, number]] : []),
      ]),
    );
    setChanged(false);
    await runAction(
      "save",
      "Saving alert preferences…",
      async () => {
        try {
          onConfigChange(await api<AlertConfig>("/api/settings/alerts", {
            method: "PUT",
            body: JSON.stringify({ ...savedAlertValues(config), ...values }),
          }));
        } catch (error) {
          setChanged(true);
          throw error;
        }
      },
      "Alert preferences saved.",
    );
  };

  return (
    <Card className="settings-card" hidden={!active} aria-label="Alert settings">
      <span id="alerts" />
      <div className="settings-title with-action">
        <span><Bell /></span>
        <div>
          <h2>Alert rules</h2>
          <p>Choose when ServerSense raises an alert, and which ones it sends to you.</p>
        </div>
      </div>
      <p className="muted settings-status">
        Every alert is recorded on the Alerts page. The switch decides whether it is also sent to
        your notification providers.
      </p>
      <form
        {...nonCredentialInput}
        className="settings-list-form"
        onChange={() => setChanged(true)}
        onSubmit={(event) => void save(event)}
      >
        <ul className="settings-rows" aria-label="Alert rules">
          {ALERTS.map(({ notify, name, detail, threshold }) => (
            <SettingLine key={notify} name={name} detail={detail} htmlFor={notify}>
              {threshold && (
                <span className="threshold">
                  <input
                    {...nonCredentialInput}
                    name={threshold.key}
                    type="number"
                    aria-label={threshold.label}
                    min={threshold.min}
                    max={threshold.max}
                    step={threshold.key === "forecast_days_threshold" ? 1 : "any"}
                    required
                    defaultValue={config[threshold.key]}
                  />
                  <span aria-hidden="true">{threshold.unit}</span>
                </span>
              )}
              <input
                {...nonCredentialInput}
                className="switch"
                id={notify}
                name={notify}
                type="checkbox"
                aria-describedby={`${notify}-detail`}
                defaultChecked={config[notify]}
              />
            </SettingLine>
          ))}
        </ul>
        <ActionFeedback status={changed && actions.save?.phase === "success" ? undefined : actions.save} />
        <div className="form-actions">
          {changed && <span className="settings-row-state warn">Unsaved changes</span>}
          <button className="primary" disabled={saving}>
            {saving ? <LoaderCircle className="spin" size={16} /> : <Save size={16} />}
            {saving ? "Saving…" : "Save alert preferences"}
          </button>
        </div>
      </form>
    </Card>
  );
}
