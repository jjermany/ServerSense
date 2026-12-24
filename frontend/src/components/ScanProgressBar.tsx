import { formatBytes } from "../api";
import type { ScanProgress } from "../types";
import ProgressBar from "./ProgressBar";

function phaseLabel(progress: ScanProgress) {
  if (progress.phase === "connecting") return "Reading your connected apps";
  if (progress.phase === "checking") return "Checking which downloads can be removed";
  return progress.current_share ? `Measuring ${progress.current_share}` : "Measuring storage";
}

function elapsed(seconds: number) {
  if (seconds < 60) return "Less than a minute so far.";
  const minutes = Math.floor(seconds / 60);
  return `${minutes} ${minutes === 1 ? "minute" : "minutes"} so far.`;
}

function measured(progress: ScanProgress) {
  if (progress.phase === "connecting") return "";
  const items = progress.items_checked.toLocaleString();
  if (progress.expected_items) {
    return `${items} of about ${progress.expected_items.toLocaleString()} files and folders. `;
  }
  if (progress.expected_bytes) {
    return `${formatBytes(progress.measured_bytes)} of about ${formatBytes(progress.expected_bytes)}. `;
  }
  return `${items} files and folders. `;
}

export default function ScanProgressBar({ progress }: { progress: ScanProgress }) {
  return (
    <ProgressBar
      name="Storage scan progress"
      label={phaseLabel(progress)}
      percent={progress.percent}
      detail={measured(progress) + elapsed(progress.elapsed_seconds)}
    />
  );
}
