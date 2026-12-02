export type ActionStatus = {
  phase: "pending" | "success" | "error";
  message: string;
};

export function ActionFeedback({ status }: { status?: ActionStatus }) {
  if (!status || status.phase === "pending") return null;
  return (
    <div
      className={`action-feedback ${status.phase}`}
      role={status.phase === "error" ? "alert" : "status"}
      aria-live="polite"
    >
      {status.message}
    </div>
  );
}
