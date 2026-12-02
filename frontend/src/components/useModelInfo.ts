import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import type { AIContextSource, AIModelInfo, AIModelTarget } from "../types";

export const MODEL_INFO_DEBOUNCE_MS = 300;

const contextSources: AIContextSource[] = ["dynamic", "loaded", "modelfile", "model_max", "default", "provider", "unknown"];

export type ModelInfoState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "ready"; info: AIModelInfo }
  | { status: "error"; error: string };

type Settled = { key: string; model: string } & (
  | { status: "ready"; info: AIModelInfo }
  | { status: "error"; error: string }
);

/** Accept only the documented shape; anything unexpected degrades to "no reasoning control". */
function normalizeModelInfo(raw: unknown, model: string): AIModelInfo {
  const value = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  const options = Array.isArray(value.reasoning_options)
    ? value.reasoning_options.filter((item): item is string => typeof item === "string")
    : [];
  const contextLength =
    typeof value.context_length === "number" && Number.isFinite(value.context_length) && value.context_length > 0
      ? value.context_length
      : null;
  const source = contextSources.includes(value.context_source as AIContextSource)
    ? (value.context_source as AIContextSource)
    : "unknown";
  return {
    model: typeof value.model === "string" ? value.model : model,
    reasoning_options: options,
    default_reasoning: typeof value.default_reasoning === "string" ? value.default_reasoning : null,
    context_length: contextLength,
    context_source: source,
    supports_tools: typeof value.supports_tools === "boolean" ? value.supports_tools : null,
  };
}

/**
 * Loads reasoning/context capabilities for a model on the saved provider connection.
 * Each request is debounced and aborted when superseded so a stale answer never wins.
 */
export function useModelInfo(target: AIModelTarget, model: string, enabled: boolean, revision: number) {
  const [settled, setSettled] = useState<Settled>();
  const [attempt, setAttempt] = useState(0);
  const trimmed = model.trim();
  const key = `${target}|${trimmed}|${revision}|${attempt}`;
  const active = enabled && trimmed !== "";

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void (async () => {
        try {
          const result = await api<unknown>(
            `/api/settings/ai/model-info?target=${target}&model=${encodeURIComponent(trimmed)}`,
            { signal: controller.signal },
          );
          if (!controller.signal.aborted) {
            setSettled({ key, model: trimmed, status: "ready", info: normalizeModelInfo(result, trimmed) });
          }
        } catch (reason) {
          if (!controller.signal.aborted) {
            setSettled({
              key,
              model: trimmed,
              status: "error",
              error: reason instanceof Error ? reason.message : "Model details could not be loaded.",
            });
          }
        }
      })();
    }, MODEL_INFO_DEBOUNCE_MS);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [active, key, target, trimmed]);

  const retry = useCallback(() => setAttempt((current) => current + 1), []);

  let state: ModelInfoState;
  if (!active) state = { status: "idle" };
  else if (!settled || settled.key !== key) {
    // A refresh of the same model (after save or retry) keeps showing the last answer instead of flashing.
    state = settled?.status === "ready" && settled.model === trimmed
      ? { status: "ready", info: settled.info }
      : { status: "loading" };
  }
  else if (settled.status === "ready") state = { status: "ready", info: settled.info };
  else state = { status: "error", error: settled.error };
  return { state, retry };
}

const reasoningLabels: Record<string, string> = {
  default: "Model default",
  off: "Off",
  on: "On",
  low: "Low",
  medium: "Medium",
  high: "High",
};

export const reasoningLabel = (value: string) =>
  reasoningLabels[value] ?? value.charAt(0).toUpperCase() + value.slice(1);

/** The reasoning value to show and save: the draft when the model offers it, otherwise the model's default. */
export function effectiveReasoning(draft: string, info: AIModelInfo | undefined): string {
  const options = info?.reasoning_options ?? [];
  if (options.length === 0) return draft;
  if (options.includes(draft)) return draft;
  if (info?.default_reasoning && options.includes(info.default_reasoning)) return info.default_reasoning;
  return options[0];
}
