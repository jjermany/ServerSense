import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api";
import { formatDateTime } from "../timeFormat";
import { useTimeZone } from "../timeZoneContext";
import ProgressBar from "./ProgressBar";

type Login = {
  state: "pending" | "signed_in" | "failed" | "cancelled" | "expired";
  verification_url?: string;
  user_code?: string;
};
type Account = {
  signed_in: boolean;
  plan: string | null;
  login: Login | null;
  measured_at: string;
  limits: Array<{
    bucket: string;
    window: string;
    used_percent: number;
    window_minutes: number | null;
    resets_at: string | null;
    exhausted: boolean;
  }>;
};

const windowLabel = ({ window, window_minutes: minutes }: Account["limits"][number]) => {
  if (!minutes) return window;
  if (minutes >= 1440) return `${Math.round(minutes / 1440)}-day limit`;
  return minutes % 60 === 0 ? `${minutes / 60}-hour limit` : `${minutes}-minute limit`;
};

export default function CodexSettings({ onSignedInChange }: { onSignedInChange?: (signedIn: boolean | undefined) => void }) {
  const { timeZone } = useTimeZone();
  const [account, setAccount] = useState<Account>();
  const [login, setLogin] = useState<Login | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const generation = useRef(0);
  const refreshing = useRef(false);
  const latestRequest = useRef(0);
  // Background polls skip while a load is in flight; a forced refresh (after a
  // user action) always issues its own request so a superseded poll cannot
  // swallow it. Only the newest request may apply its result.
  const refresh = useCallback(async (force = false) => {
    if (refreshing.current && !force) return;
    refreshing.current = true;
    const request = ++latestRequest.current;
    const current = generation.current;
    const isCurrent = () => request === latestRequest.current && current === generation.current;
    try {
      const result = await api<Account>("/api/settings/ai/codex/account");
      if (!isCurrent()) return;
      setAccount(result);
      setLogin(result.login);
      setError("");
    } catch (cause) {
      if (isCurrent()) {
        setError(cause instanceof Error ? cause.message : "Could not load the Codex account.");
      }
    } finally {
      if (request === latestRequest.current) refreshing.current = false;
    }
  }, []);

  useEffect(() => {
    let active = true;
    queueMicrotask(() => { if (active) void refresh(); });
    return () => { active = false; generation.current += 1; };
  }, [refresh]);

  useEffect(() => {
    if (login?.state !== "pending" && !(login?.state === "signed_in" && !account?.signed_in)) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void refresh();
    }, 3000);
    const visible = () => {
      if (document.visibilityState === "visible") void refresh();
    };
    document.addEventListener("visibilitychange", visible);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", visible);
    };
  }, [login?.state, account?.signed_in, refresh]);

  const signedIn = account?.signed_in;
  useEffect(() => {
    onSignedInChange?.(signedIn);
  }, [signedIn, onSignedInChange]);

  const action = async (kind: "login" | "cancel" | "logout" | "refresh") => {
    generation.current += 1;
    setBusy(true);
    setError("");
    try {
      if (kind === "login") {
        setLogin(await api<Login>("/api/settings/ai/codex/login", { method: "POST" }));
      } else {
        if (kind !== "refresh") {
          await api(`/api/settings/ai/codex/${kind === "cancel" ? "login" : "account"}`, { method: "DELETE" });
          setLogin(null);
          if (kind === "logout") setAccount(undefined);
        }
        await refresh(true);
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Codex account action failed. Please retry.");
    } finally {
      setBusy(false);
    }
  };

  const pendingLogin = login?.state === "pending";
  return (
    <div className="codex-settings">
      <p role="status">
        {account?.signed_in ? `ChatGPT connected${account.plan ? ` (${account.plan})` : ""}` : "ChatGPT is not connected."}
        {busy ? " Updating account…" : ""}
      </p>
      <p className="muted">
        Answers, dashboard summaries and alert explanations use your ChatGPT plan. Sign-in stays on
        this server after a restart.
      </p>
      {pendingLogin && (
        <div className="codex-device-login">
          <p>Open <a href={login.verification_url} target="_blank" rel="noopener noreferrer">ChatGPT device sign-in</a> and enter this one-time code:</p>
          <strong>{login.user_code}</strong>
          <p className="muted">
            Keep the code private; it expires after 15 minutes. If ChatGPT refuses it, turn on
            device-code login in your ChatGPT security settings.
          </p>
        </div>
      )}
      {(login?.state === "failed" || login?.state === "expired") && <p className="form-error" role="alert">Device sign-in {login.state}. Start a new sign-in to retry.</p>}
      {error && <p className="form-error" role="alert">{error}</p>}
      {account?.signed_in && (
        <div className="codex-usage" role="group" aria-label="Codex subscription usage">
          {account.limits.length ? account.limits.map((limit, index) => {
            const label = `${limit.bucket.charAt(0).toUpperCase()}${limit.bucket.slice(1)}, ${windowLabel(limit)}`;
            return (
              <ProgressBar
                key={`${limit.bucket}-${limit.window}-${index}`}
                name={`${label} used`}
                label={`${label} used`}
                percent={Math.round(limit.used_percent)}
                detail={`${limit.exhausted ? "This allowance is exhausted. " : ""}${limit.resets_at ? `Resets ${formatDateTime(limit.resets_at, timeZone)}.` : "The reset time has not been reported."}`}
              />
            );
          }) : <p className="muted">OpenAI has not reported usage or reset times.</p>}
          <small className="muted">Checked {formatDateTime(account.measured_at, timeZone)}. Codex used elsewhere counts too.</small>
        </div>
      )}
      <div className="form-actions row-actions">
        {account?.signed_in && (
          <button type="button" className="secondary danger" disabled={busy} onClick={() => void action("logout")}>Sign out of ChatGPT</button>
        )}
        <button type="button" className="secondary" disabled={busy} onClick={() => void action("refresh")}>Refresh account and usage</button>
        {pendingLogin ? (
          <button type="button" className="secondary" disabled={busy} onClick={() => void action("cancel")}>Cancel sign-in</button>
        ) : !account?.signed_in && (
          <button type="button" className="primary" disabled={busy} onClick={() => void action("login")}>Sign in with ChatGPT</button>
        )}
      </div>
    </div>
  );
}
