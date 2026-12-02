import { useCallback, useState } from "react";
import type { ActionStatus } from "./ActionFeedback";

/** Tracks pending/success/error feedback per action key so each control reports next to itself. */
export function useActionStatus() {
  const [actions, setActions] = useState<Record<string, ActionStatus>>({});
  const runAction = useCallback(
    async <T,>(
      key: string,
      pendingMessage: string,
      request: () => Promise<T>,
      successMessage: string | ((result: T) => string),
    ) => {
      setActions((current) => ({ ...current, [key]: { phase: "pending", message: pendingMessage } }));
      try {
        const result = await request();
        setActions((current) => ({
          ...current,
          [key]: {
            phase: "success",
            message: typeof successMessage === "function" ? successMessage(result) : successMessage,
          },
        }));
      } catch (error) {
        setActions((current) => ({
          ...current,
          [key]: { phase: "error", message: error instanceof Error ? error.message : "Request failed" },
        }));
      }
    },
    [],
  );
  return { actions, runAction };
}
