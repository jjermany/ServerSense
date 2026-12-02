import { useCallback, useEffect, useRef, useState } from "react";
import { LoaderCircle, RefreshCw } from "lucide-react";
import { api } from "../api";
import { nonCredentialInput } from "../autofill";
import type { AIModelOption, AIModelTarget } from "../types";

const MANUAL_MODEL_OPTION = "__custom__";

type Props = {
  id: string;
  name: string;
  target: AIModelTarget;
  provider: string;
  value: string;
  onChange: (value: string) => void;
  /**
   * Set when the provider connection shown is the saved one. Discovery runs on the saved
   * connection, so it auto-runs once for each newly saved connection and never for drafts.
   */
  savedConnectionKey: string | null;
};

type Discovery = {
  provider: string;
  models: AIModelOption[];
};

type Feedback = { phase: "pending" | "success" | "error"; message: string; manual: boolean };

const parseModels = (raw: unknown): AIModelOption[] => {
  const list = raw && typeof raw === "object" ? (raw as { models?: unknown }).models : undefined;
  if (!Array.isArray(list)) return [];
  return list.filter(
    (item): item is AIModelOption => Boolean(item) && typeof (item as AIModelOption).id === "string",
  );
};

export default function DetectedModelPicker({ id, name, target, provider, value, onChange, savedConnectionKey }: Props) {
  const [discovery, setDiscovery] = useState<Discovery>();
  const [manual, setManual] = useState(false);
  const [feedback, setFeedback] = useState<Feedback>();
  const discoveredKey = useRef<string | null>(null);
  const controllerRef = useRef<AbortController | null>(null);

  const discover = useCallback(
    async (isManual: boolean) => {
      controllerRef.current?.abort();
      const controller = new AbortController();
      controllerRef.current = controller;
      setFeedback({ phase: "pending", message: "Detecting models…", manual: isManual });
      try {
        const result = await api<unknown>(
          target === "fallback" ? "/api/settings/ai/models?target=fallback" : "/api/settings/ai/models",
          { signal: controller.signal },
        );
        if (controller.signal.aborted) return;
        const models = parseModels(result);
        setDiscovery({ provider, models });
        if (isManual) setManual(false);
        setFeedback({
          phase: "success",
          message: `Found ${models.length} model${models.length === 1 ? "" : "s"}.`,
          manual: isManual,
        });
      } catch (reason) {
        if (controller.signal.aborted) return;
        setFeedback({
          phase: "error",
          message: reason instanceof Error ? reason.message : "Models could not be detected.",
          manual: isManual,
        });
      }
    },
    [provider, target],
  );

  useEffect(() => {
    if (!savedConnectionKey || discoveredKey.current === savedConnectionKey) return;
    discoveredKey.current = savedConnectionKey;
    void discover(false);
  }, [discover, savedConnectionKey]);

  useEffect(
    () => () => {
      // An aborted request never finished: forget it so a remount (including React
      // StrictMode's development double-mount) detects the models again.
      controllerRef.current?.abort();
      discoveredKey.current = null;
    },
    [],
  );

  // A list discovered for another provider is never offered for this one.
  const models = discovery?.provider === provider ? discovery.models : [];
  const showList = models.length > 0 && !manual;
  const pending = feedback?.phase === "pending";

  return (
    <>
      <span className="input-action">
        {showList ? (
          <select
            id={id}
            name={name}
            value={value}
            onChange={(event) => {
              if (event.target.value === MANUAL_MODEL_OPTION) setManual(true);
              else onChange(event.target.value);
            }}
          >
            <option value="">Select a detected model</option>
            {value && !models.some((item) => item.id === value) && (
              <option value={value}>{value} (current selection)</option>
            )}
            {models.map((item) => (
              <option key={item.id} value={item.id}>
                {item.id}
                {item.supports_tools === false ? " (no tool support)" : ""}
              </option>
            ))}
            <option value={MANUAL_MODEL_OPTION}>Enter a model name manually…</option>
          </select>
        ) : (
          <input
            {...nonCredentialInput}
            id={id}
            name={name}
            value={value}
            onChange={(event) => onChange(event.target.value)}
            placeholder="e.g. llama3.2:3b"
          />
        )}
        <button
          type="button"
          className="secondary"
          onClick={() => void discover(true)}
          disabled={pending}
          aria-label={target === "fallback" ? "Refresh fallback models" : "Refresh models"}
        >
          {pending ? <LoaderCircle className="spin" size={14} /> : <RefreshCw size={14} />} Refresh
        </button>
      </span>
      {models.length > 0 && manual && (
        <button type="button" className="link-button model-list-toggle" onClick={() => setManual(false)}>
          Choose from {models.length} detected model{models.length === 1 ? "" : "s"}
        </button>
      )}
      {pending && !feedback.manual && <small className="model-meta">Detecting models…</small>}
      {feedback?.phase === "error" && (
        <small className="model-meta is-warning" role={feedback.manual ? "alert" : undefined}>
          Models could not be detected: {feedback.message} You can still enter a model name.
        </small>
      )}
      {feedback?.phase === "success" && feedback.manual && (
        <small className="model-meta" role="status">{feedback.message}</small>
      )}
      {feedback?.phase === "success" && !feedback.manual && models.length === 0 && (
        <small className="model-meta">No models were reported by this endpoint. Enter a model name.</small>
      )}
    </>
  );
}
