/** A labelled progress bar. Without a percentage it only shows that work is going on. */
export default function ProgressBar({
  label,
  name,
  percent,
  detail,
}: {
  label: string;
  name: string;
  percent: number | null;
  detail?: string;
}) {
  return (
    <div className="progress">
      <div className="progress-head">
        <span>{label}</span>
        {percent !== null && <strong>{percent}%</strong>}
      </div>
      <div
        className={percent === null ? "progress-track waiting" : "progress-track"}
        role="progressbar"
        aria-label={name}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent ?? undefined}
        aria-valuetext={percent === null ? label : `${percent}%, ${label}`}
      >
        <i style={percent === null ? undefined : { width: `${percent}%` }} />
      </div>
      {detail && <small>{detail}</small>}
    </div>
  );
}
