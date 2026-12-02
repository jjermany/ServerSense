import { RefreshCw } from "lucide-react";
import type { AIContextSource } from "../types";
import { nonCredentialInput } from "../autofill";
import { effectiveReasoning, reasoningLabel, type ModelInfoState } from "./useModelInfo";

const contextSourceLabels: Record<AIContextSource, string | null> = {
  dynamic: null,
  loaded: "loaded in Ollama",
  modelfile: "from the model's configuration",
  model_max: "model maximum",
  default: "provider default",
  provider: "reported by the provider",
  unknown: null,
};

export function DetectedContext({ state }: { state: ModelInfoState }) {
  if (state.status !== "ready") return null;
  const { context_length: length, context_source: source, supports_tools: tools } = state.info;
  const sourceLabel = contextSourceLabels[source];
  return (
    <>
      {source === "dynamic" ? (
        <small className="model-meta">
          Context: sized automatically{length !== null ? ` up to ${length.toLocaleString("en-US")} tokens` : ""}
        </small>
      ) : length !== null && (
        <small className="model-meta">
          Detected context: {length.toLocaleString("en-US")} tokens{sourceLabel ? ` (${sourceLabel})` : ""}
        </small>
      )}
      {tools === false && (
        <small className="model-meta">
          This model does not report tool support, so SENSE answers from a pre-gathered telemetry snapshot.
        </small>
      )}
    </>
  );
}

type ReasoningProps = {
  id: string;
  name: string;
  label: string;
  state: ModelInfoState;
  value: string;
  onChange: (value: string) => void;
  onRetry: () => void;
  /** Shown instead of a request when the provider connection on screen is not saved yet. */
  pendingSave: boolean;
};

export function ReasoningField({ id, name, label, state, value, onChange, onRetry, pendingSave }: ReasoningProps) {
  if (pendingSave) {
    return (
      <p className="model-capability-note">
        Save to detect this model's context size and reasoning options.
      </p>
    );
  }
  if (state.status === "error") {
    return (
      <p className="model-capability-note">
        Model details are unavailable right now, so reasoning options are hidden.
        <button type="button" className="link-button" onClick={onRetry}>
          <RefreshCw size={13} /> Retry
        </button>
      </p>
    );
  }
  if (state.status !== "ready" || state.info.reasoning_options.length === 0) return null;
  const selected = effectiveReasoning(value, state.info);
  return (
    <div className="settings-field">
      <label htmlFor={id}>{label}</label>
      <select {...nonCredentialInput} id={id} name={name} value={selected} onChange={(event) => onChange(event.target.value)}>
        {state.info.reasoning_options.map((option) => (
          <option key={option} value={option}>
            {reasoningLabel(option)}
          </option>
        ))}
      </select>
      <small>Higher reasoning can improve analysis but responds more slowly.</small>
    </div>
  );
}
