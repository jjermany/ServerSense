import { describe, expect, it } from "vitest";
import {
  formatChartTime,
  formatDate,
  formatDateTime,
  formatPowerOnAge,
  formatRangeChartTick,
  localHour,
} from "./timeFormat";

describe("configured timezone formatting", () => {
  it("uses the selected timezone even when it changes the calendar day", () => {
    const timestamp = "2026-09-02T02:00:00Z";

    expect(formatDate(timestamp, "America/Chicago")).toContain("Sep 1, 2026");
    expect(formatDate("2026-09-02T02:00:00", "America/Chicago")).toContain(
      "Sep 1, 2026",
    );
    expect(formatDate(timestamp, "UTC")).toContain("Sep 2, 2026");
    expect(formatDateTime(timestamp, "America/Chicago")).toContain("CDT");
    expect(formatDateTime(timestamp, "America/Chicago")).toMatch(/9:00 PM/);
    expect(formatChartTime(timestamp, "America/Chicago")).toMatch(/9:00 PM/);
    expect(formatChartTime(timestamp, "UTC")).toMatch(/2:00 AM/);
    expect(formatRangeChartTick(timestamp, "24h", "America/Chicago")).toMatch(
      /9:00 PM/,
    );
    expect(
      formatRangeChartTick(timestamp, "30d", "America/Chicago"),
    ).toContain("Sep 1, 2026");
    expect(localHour(new Date(timestamp), "America/Chicago")).toBe(21);
  });
});

describe("power-on age", () => {
  it("shows hours, then days, then years", () => {
    expect(formatPowerOnAge(1)).toBe("1 hour");
    expect(formatPowerOnAge(47)).toBe("47 hours");
    expect(formatPowerOnAge(48)).toBe("2 days");
    expect(formatPowerOnAge(8765)).toBe("365 days");
    expect(formatPowerOnAge(8766)).toBe("1.0 years");
    expect(formatPowerOnAge(43_812)).toBe("5.0 years");
  });

  it("has no age when SMART reported no usable count", () => {
    expect(formatPowerOnAge(undefined)).toBeNull();
    expect(formatPowerOnAge(null)).toBeNull();
    expect(formatPowerOnAge(-1)).toBeNull();
    expect(formatPowerOnAge(Number.NaN)).toBeNull();
  });
});
