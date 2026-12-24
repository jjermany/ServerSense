import { FormEvent, useCallback, useEffect, useState } from "react";
import {
  ArrowRight,
  Download,
  KeyRound,
  ShieldCheck,
  Smartphone,
} from "lucide-react";
import { api } from "../api";
import SettingLine from "./SettingLine";
import { Card } from "./UI";

const LOW_RECOVERY_CODES = 2;

type MFAStatus = { enabled: boolean; recovery_codes_remaining: number };
type Enrollment = {
  secret: string;
  qr_code: string;
  expires_in_seconds: number;
};

export default function SecuritySettings({ active = true }: { active?: boolean }) {
  const [status, setStatus] = useState<MFAStatus>();
  const [enrollment, setEnrollment] = useState<Enrollment>();
  const [recoveryCodes, setRecoveryCodes] = useState<string[]>([]);
  const [action, setAction] = useState<"disable" | "recovery-codes" | null>(
    null,
  );
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  const loadStatus = useCallback((signal?: AbortSignal) => {
    void api<MFAStatus>("/api/auth/mfa", { signal })
      .then((result) => {
        if (signal?.aborted) return;
        setError("");
        setStatus(result);
      })
      .catch((reason: unknown) => {
        if (signal?.aborted) return;
        setError(
          reason instanceof Error
            ? reason.message
            : "Unable to load MFA status",
        );
      });
  }, []);
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    loadStatus(controller.signal);
    return () => controller.abort();
  }, [active, loadStatus]);

  const cancel = () => {
    setEnrollment(undefined);
    setAction(null);
    setPassword("");
    setCode("");
    setError("");
    setMessage("");
  };
  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setBusy(true);
    setError("");
    setMessage("");
    const operation = action ?? (enrollment ? "confirm" : "setup");
    try {
      const payload = { password, ...(operation !== "setup" ? { code } : {}) };
      if (operation === "setup") {
        const result = await api<Enrollment>("/api/auth/mfa/setup", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        setEnrollment(result);
      } else {
        const result = await api<{
          enabled: boolean;
          recovery_codes?: string[];
        }>(`/api/auth/mfa/${operation}`, {
          method: "POST",
          body: JSON.stringify(payload),
        });
        setStatus({
          enabled: result.enabled,
          recovery_codes_remaining: result.recovery_codes?.length ?? 0,
        });
        setRecoveryCodes(result.recovery_codes ?? []);
        cancel();
        setMessage(
          result.enabled
            ? "MFA is enabled. Other sessions have been signed out."
            : "MFA is disabled. Other sessions have been signed out.",
        );
      }
    } catch (reason) {
      setError(
        reason instanceof Error ? reason.message : "Unable to update MFA",
      );
      setCode("");
    } finally {
      setBusy(false);
    }
  };
  const downloadCodes = () => {
    const blob = new Blob(
      [
        "ServerSense MFA recovery codes\nKeep these somewhere private. Each code can be used once, with your password.\n\n",
        recoveryCodes.join("\n"),
        "\n",
      ],
      { type: "text/plain" },
    );
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "serversense-recovery-codes.txt";
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  return (
    <Card className="settings-card security-card">
      <span id="security" />
      <div className="settings-title with-action">
        <span>
          <ShieldCheck />
        </span>
        <div>
          <h2>Account security</h2>
          <p>Add a one-time code to your sign-in, so a password alone is not enough.</p>
        </div>
        {status && (
          <p
            className={`mfa-status ${status.enabled ? "is-enabled" : "is-off"}`}
          >
            Authenticator MFA:{" "}
            <strong>{status.enabled ? "Enabled" : "Off"}</strong>
          </p>
        )}
      </div>
      {!status && !error && <p role="status">Loading security settings...</p>}
      {message && (
        <p className="action-feedback success" role="status">
          {message}
        </p>
      )}
      {error && (
        <p className="form-error" role="alert">
          {error}
        </p>
      )}
      {!status && error && (
        <button type="button" className="secondary" onClick={() => loadStatus()}>
          Retry security settings
        </button>
      )}
      {recoveryCodes.length > 0 ? (
        <section className="mfa-recovery" aria-label="Recovery codes">
          <h3>Save your recovery codes</h3>
          <p>
            These codes are shown only now. Store them in a password manager or
            another safe place. Each code works once with your password if you
            lose your authenticator.
          </p>
          <ul>
            {recoveryCodes.map((value) => (
              <li key={value}>
                <code>{value}</code>
              </li>
            ))}
          </ul>
          <div className="mfa-actions">
            <button type="button" className="secondary" onClick={downloadCodes}>
              <Download size={15} aria-hidden="true" />
              Download recovery codes
            </button>
            <button
              type="button"
              className="primary"
              onClick={() => setRecoveryCodes([])}
            >
              I saved my recovery codes
            </button>
          </div>
        </section>
      ) : status && (!status.enabled || action) ? (
        <form
          className={`settings-form mfa-form ${enrollment ? "is-enrolling" : action ? "is-managing" : "is-starting"}`}
          onSubmit={submit}
        >
          {!status.enabled && !enrollment && (
            <div className="mfa-intro">
              <h3>Set up an authenticator app</h3>
              <p>
                Your phone then shows a new code every 30 seconds. MFA stays off
                until you finish all three steps.
              </p>
              <ol className="mfa-steps" aria-label="MFA setup steps">
                <li>
                  <span>1</span>Confirm password
                </li>
                <li>
                  <span>2</span>Scan QR code
                </li>
                <li>
                  <span>3</span>Save recovery codes
                </li>
              </ol>
            </div>
          )}
          {action && (
            <h3>{action === "disable" ? "Disable MFA" : "Replace recovery codes"}</h3>
          )}
          {action === "disable" && (
            <p>
              Disabling MFA removes the second step from login. Confirm with
              your password and a current authenticator or unused recovery code.
            </p>
          )}
          {action === "recovery-codes" && (
            <p>
              This replaces all existing recovery codes. Confirm with your
              password and a current authenticator or unused recovery code.
            </p>
          )}
          <label className="mfa-password-field">
            Current password
            <input
              type="password"
              aria-label="Current password"
              aria-describedby={!enrollment && !action ? "mfa-password-hint" : undefined}
              autoComplete="current-password"
              value={password}
              maxLength={256}
              required
              disabled={busy}
              onChange={(event) => setPassword(event.target.value)}
            />
            {!enrollment && !action && (
              <small id="mfa-password-hint">Confirm it’s you to start setup.</small>
            )}
          </label>
          {enrollment && (
            <div className="mfa-enrollment">
              <img
                src={enrollment.qr_code}
                alt="Scan this QR code with your authenticator app"
                className="mfa-qr"
              />
              <div>
                <h3>Scan with your authenticator</h3>
                <p>
                  Use an app such as Google Authenticator, Microsoft
                  Authenticator, or 1Password. Setup expires after 10 minutes.
                </p>
                <label>
                  Manual setup key
                  <input
                    readOnly
                    value={enrollment.secret}
                    spellCheck={false}
                    autoComplete="off"
                  />
                </label>
                <p>
                  For manual setup, choose a time-based code with 6 digits and a
                  30-second interval.
                </p>
              </div>
            </div>
          )}
          {(enrollment || action) && (
            <label className="mfa-code-field">
              {enrollment
                ? "Authenticator code"
                : "Authenticator or recovery code"}
              <input
                autoComplete="one-time-code"
                inputMode={enrollment ? "numeric" : "text"}
                value={code}
                maxLength={enrollment ? 6 : 64}
                pattern={enrollment ? "[0-9]{6}" : undefined}
                required
                disabled={busy}
                onChange={(event) => setCode(event.target.value)}
                className={enrollment ? "mfa-otp-input" : undefined}
                placeholder={enrollment ? "000000" : undefined}
              />
            </label>
          )}
          <div className="mfa-actions">
            <button className="primary" disabled={busy}>
              {busy
                ? "Please wait..."
                : action === "disable"
                  ? "Confirm disable MFA"
                  : action === "recovery-codes"
                    ? "Generate new recovery codes"
                    : enrollment
                      ? "Verify and enable MFA"
                      : "Set up MFA"}
              {!busy && !enrollment && !action && (
                <ArrowRight size={15} aria-hidden="true" />
              )}
            </button>
            {(enrollment || action) && (
              <button
                type="button"
                className="secondary"
                disabled={busy}
                onClick={cancel}
              >
                Cancel
              </button>
            )}
          </div>
        </form>
      ) : status?.enabled ? (
        <ul className="settings-rows">
          <SettingLine
            icon={<Smartphone size={18} />}
            name="Authenticator app"
            detail="Its code is required after your password, on your network and remotely."
          >
            <button
              type="button"
              className="secondary danger"
              onClick={() => {
                cancel();
                setAction("disable");
              }}
            >
              Disable MFA
            </button>
          </SettingLine>
          <SettingLine
            icon={<KeyRound size={18} />}
            name="Recovery codes"
            detail={
              <span className={status.recovery_codes_remaining <= LOW_RECOVERY_CODES ? "is-low" : undefined}>
                You have {status.recovery_codes_remaining} recovery{" "}
                {status.recovery_codes_remaining === 1 ? "code" : "codes"} remaining, for signing in without your
                authenticator.
              </span>
            }
          >
            <button
              type="button"
              className="secondary"
              onClick={() => {
                cancel();
                setAction("recovery-codes");
              }}
            >
              Replace recovery codes
            </button>
          </SettingLine>
        </ul>
      ) : null}
    </Card>
  );
}
