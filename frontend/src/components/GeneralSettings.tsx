import { type FormEvent, useState } from "react";
import { Activity, Clock, LoaderCircle, Save, Server, SlidersHorizontal } from "lucide-react";
import { api } from "../api";
import { nonCredentialInput } from "../autofill";
import { useTimeZone } from "../timeZoneContext";
import { ActionFeedback } from "./ActionFeedback";
import SettingLine from "./SettingLine";
import SettingsRow from "./SettingsRow";
import { Card } from "./UI";
import { useActionStatus } from "./useActionStatus";

export type GeneralConfig = {
  server_name?: string;
  demo_mode?: boolean;
  timezone: string;
  timezone_source: "environment" | "settings" | "default" | "invalid_environment";
  timezone_configurable: boolean;
  timezone_warning?: string | null;
};

export default function GeneralSettings({
  config,
  onConfigChange,
  active,
}: {
  config: GeneralConfig;
  onConfigChange: (config: GeneralConfig) => void;
  active: boolean;
}) {
  const { setTimeZone } = useTimeZone();
  const { actions, runAction } = useActionStatus();
  const [timezone, setTimezone] = useState(config.timezone);
  const [open, setOpen] = useState(false);
  const saving = actions.save?.phase === "pending";
  const unsaved = timezone !== config.timezone;
  const save = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    await runAction(
      "save",
      "Saving timezone…",
      async () => {
        const updated = await api<GeneralConfig>("/api/settings/general", {
          method: "PUT",
          body: JSON.stringify({ timezone }),
        });
        onConfigChange(updated);
        setTimezone(updated.timezone);
        setTimeZone(updated.timezone);
      },
      "Timezone saved.",
    );
  };

  return (
    <Card className="settings-card" hidden={!active} aria-label="General settings">
      <span id="monitoring" />
      <div className="settings-title with-action">
        <span><SlidersHorizontal /></span>
        <div>
          <h2>General &amp; monitoring</h2>
          <p>What this ServerSense watches and how it shows dates and times.</p>
        </div>
      </div>
      <p className="muted settings-status">
        Monitoring, forecasts and alerts keep running when SENSE AI is off or unavailable.
      </p>
      {config.timezone_warning && <p className="form-error" role="alert">{config.timezone_warning}</p>}
      <ul className="settings-rows">
        <SettingLine icon={<Server size={18} />} name="Server" detail="The name chosen during setup.">
          <strong>{config.server_name || "ServerSense Host"}</strong>
        </SettingLine>
        <SettingLine
          icon={<Activity size={18} />}
          name="Monitoring mode"
          detail="Locked after setup, so demo and live data never mix."
        >
          <strong>{config.demo_mode ? "Demo data" : "Live monitoring"}</strong>
        </SettingLine>
        {config.timezone_configurable ? (
          <SettingsRow
            id="general-timezone"
            icon={<Clock size={18} />}
            name="Timezone"
            detail="Used for every date and time shown"
            state={unsaved ? "Unsaved changes" : config.timezone}
            tone={unsaved ? "warn" : "neutral"}
            open={open}
            onToggle={() => setOpen(!open)}
          >
            <form {...nonCredentialInput} onSubmit={(event) => void save(event)}>
              <div className="field-grid single">
                <label>
                  Display timezone
                  <input
                    {...nonCredentialInput}
                    name="timezone"
                    value={timezone}
                    onChange={(event) => setTimezone(event.target.value)}
                    placeholder="America/Chicago"
                    required
                  />
                  <small>
                    Use a name such as America/Chicago. You can change it here because the container
                    has no TZ variable.
                  </small>
                </label>
              </div>
              <ActionFeedback status={actions.save} />
              <div className="form-actions row-actions">
                <button className="primary" disabled={saving}>
                  {saving ? <LoaderCircle className="spin" size={16} /> : <Save size={16} />}
                  Save timezone
                </button>
              </div>
            </form>
          </SettingsRow>
        ) : (
          <SettingLine
            icon={<Clock size={18} />}
            name="Timezone"
            detail={<>Set by the container&apos;s <code>TZ</code> variable.</>}
          >
            <strong>{config.timezone}</strong>
          </SettingLine>
        )}
      </ul>
    </Card>
  );
}
