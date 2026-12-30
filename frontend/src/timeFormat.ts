export function parseTimestamp(value: string | Date) {
  if (value instanceof Date) return value;
  const explicitZone = /(?:Z|[+-]\d{2}:\d{2})$/i.test(value);
  return new Date(explicitZone ? value : `${value}Z`);
}

export function formatDateTime(value: string | Date, timeZone: string) {
  return new Intl.DateTimeFormat(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    hour12: true,
    timeZone,
    timeZoneName: "short",
  }).format(parseTimestamp(value));
}

export function formatDate(value: string | Date, timeZone: string) {
  return new Intl.DateTimeFormat(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    timeZone,
  }).format(parseTimestamp(value));
}

export function formatTime(value: string | Date, timeZone: string) {
  return new Intl.DateTimeFormat(undefined, {
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
    hour12: true,
    timeZone,
    timeZoneName: "short",
  }).format(parseTimestamp(value));
}

export function formatChartTime(value: string | Date, timeZone: string) {
  return new Intl.DateTimeFormat(undefined, {
    hour: "numeric",
    minute: "2-digit",
    hour12: true,
    timeZone,
  }).format(parseTimestamp(value));
}

export function formatRangeChartTick(
  value: string | Date,
  range: string,
  timeZone: string,
) {
  return range === "24h"
    ? formatChartTime(value, timeZone)
    : formatDate(value, timeZone);
}

const HOURS_PER_YEAR = 8766;

/** A SMART power-on hour count as an age, or null when it was not reported. */
export function formatPowerOnAge(hours: number | null | undefined) {
  if (hours == null || !Number.isFinite(hours) || hours < 0) return null;
  if (hours < 48) {
    const whole = Math.floor(hours);
    return `${whole} ${whole === 1 ? "hour" : "hours"}`;
  }
  if (hours < HOURS_PER_YEAR) return `${Math.floor(hours / 24)} days`;
  return `${(hours / HOURS_PER_YEAR).toFixed(1)} years`;
}

export function localHour(value: Date, timeZone: string) {
  const hour = new Intl.DateTimeFormat("en-US", {
    hour: "numeric",
    hourCycle: "h23",
    timeZone,
  })
    .formatToParts(value)
    .find((part) => part.type === "hour")?.value;
  return Number(hour ?? 0);
}
