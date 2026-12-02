import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api";
import { clearLiveQueryCache, combineStaleness, useLiveQuery } from "./useLiveQuery";

vi.mock("../api", () => ({ api: vi.fn() }));

function PathProbe({ path }: { path: string }) {
  const { data } = useLiveQuery<{ value: number }>(path, 60_000);
  return <span>{data?.value ?? "loading"}</span>;
}

function StaleProbe() {
  const { data, error, stale, lastUpdatedAt } = useLiveQuery<{ value: number }>(
    "/api/live",
    60_000,
  );
  return (
    <div>
      <span data-testid="value">{data?.value ?? "none"}</span>
      <span data-testid="error">{error}</span>
      <span data-testid="stale">{String(stale)}</span>
      <span data-testid="updated">{lastUpdatedAt ?? "never"}</span>
    </div>
  );
}

function Probe({ intervalMs }: { intervalMs: number }) {
  const { data } = useLiveQuery<{ value: number }>("/api/live", intervalMs);
  return <span>{data?.value ?? "loading"}</span>;
}

describe("useLiveQuery", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.mocked(api).mockReset();
    clearLiveQueryCache();
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      value: "visible",
    });
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
  });

  it("uses the configured interval and refreshes when a hidden tab becomes visible", async () => {
    vi.mocked(api)
      .mockResolvedValueOnce({ value: 1 })
      .mockResolvedValueOnce({ value: 2 })
      .mockResolvedValueOnce({ value: 3 });

    render(<Probe intervalMs={60_000} />);
    await act(async () => undefined);
    expect(screen.getByText("1")).toBeVisible();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(screen.getByText("2")).toBeVisible();

    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      value: "hidden",
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(api).toHaveBeenCalledTimes(2);

    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      value: "visible",
    });
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(screen.getByText("3")).toBeVisible();
  });

  it("keeps the latest data visible when a page remounts", async () => {
    vi.mocked(api).mockResolvedValueOnce({ value: 1 });
    const first = render(<Probe intervalMs={60_000} />);
    await act(async () => undefined);
    expect(screen.getByText("1")).toBeVisible();
    first.unmount();

    vi.mocked(api).mockImplementationOnce(() => new Promise(() => undefined));
    render(<Probe intervalMs={60_000} />);

    expect(screen.getByText("1")).toBeVisible();
  });
  it("never shows the previous path's data after the path changes", async () => {
    let resolveSecond: (value: { value: number }) => void = () => undefined;
    vi.mocked(api)
      .mockResolvedValueOnce({ value: 90 })
      .mockImplementationOnce(() => new Promise((resolve) => { resolveSecond = resolve; }));

    const { rerender } = render(<PathProbe path="/api/history?range=90d" />);
    await act(async () => undefined);
    expect(screen.getByText("90")).toBeVisible();

    rerender(<PathProbe path="/api/history?range=24h" />);
    expect(screen.getByText("loading")).toBeVisible();
    await act(async () => resolveSecond({ value: 24 }));
    expect(screen.getByText("24")).toBeVisible();
  });

  it("reports a failed first load as an error rather than stale data", async () => {
    vi.mocked(api).mockRejectedValueOnce(new Error("Backend unavailable"));
    render(<StaleProbe />);
    await act(async () => undefined);
    expect(screen.getByTestId("error")).toHaveTextContent("Backend unavailable");
    expect(screen.getByTestId("stale")).toHaveTextContent("false");
    expect(screen.getByTestId("updated")).toHaveTextContent("never");
  });

  it("marks existing data stale when a refresh fails and clears it on recovery", async () => {
    vi.setSystemTime(new Date("2026-08-26T19:14:00Z"));
    const firstLoad = Date.now();
    vi.mocked(api)
      .mockResolvedValueOnce({ value: 1 })
      .mockRejectedValueOnce(new Error("Gateway timeout"))
      .mockResolvedValueOnce({ value: 2 });

    render(<StaleProbe />);
    await act(async () => undefined);
    expect(screen.getByTestId("value")).toHaveTextContent("1");
    expect(screen.getByTestId("stale")).toHaveTextContent("false");
    expect(screen.getByTestId("updated")).toHaveTextContent(String(firstLoad));

    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(screen.getByTestId("value")).toHaveTextContent("1");
    expect(screen.getByTestId("stale")).toHaveTextContent("true");
    expect(screen.getByTestId("error")).toHaveTextContent("");
    expect(screen.getByTestId("updated")).toHaveTextContent(String(firstLoad));

    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(screen.getByTestId("value")).toHaveTextContent("2");
    expect(screen.getByTestId("stale")).toHaveTextContent("false");
    expect(screen.getByTestId("updated")).toHaveTextContent(String(firstLoad + 120_000));
  });

  it("keeps the fetch time of cached data across remounts", async () => {
    vi.setSystemTime(new Date("2026-08-26T19:14:00Z"));
    const firstLoad = Date.now();
    vi.mocked(api).mockResolvedValueOnce({ value: 1 });
    const first = render(<StaleProbe />);
    await act(async () => undefined);
    first.unmount();

    vi.mocked(api).mockRejectedValueOnce(new Error("Offline"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    render(<StaleProbe />);
    await act(async () => undefined);
    expect(screen.getByTestId("value")).toHaveTextContent("1");
    expect(screen.getByTestId("stale")).toHaveTextContent("true");
    expect(screen.getByTestId("updated")).toHaveTextContent(String(firstLoad));
  });

  it("combines several queries using the oldest stale fetch time", () => {
    const refreshA = vi.fn();
    const refreshB = vi.fn();
    const refreshC = vi.fn();
    const combined = combineStaleness([
      { stale: true, lastUpdatedAt: 2_000, refresh: refreshA },
      { stale: false, lastUpdatedAt: 500, refresh: refreshB },
      { stale: true, lastUpdatedAt: 1_000, refresh: refreshC },
    ]);
    expect(combined.stale).toBe(true);
    expect(combined.lastUpdatedAt).toBe(1_000);
    combined.onRetry();
    expect(refreshA).toHaveBeenCalledOnce();
    expect(refreshB).not.toHaveBeenCalled();
    expect(refreshC).toHaveBeenCalledOnce();
    expect(combineStaleness([{ stale: false, refresh: refreshB }]).stale).toBe(false);
  });
});
