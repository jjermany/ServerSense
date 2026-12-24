import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api";
import { clearLiveQueryCache, SLOW_REFRESH_INTERVAL_MS } from "../hooks/useLiveQuery";
import StoragePage from "./StoragePage";

vi.mock("../api", () => ({
  api: vi.fn(),
  formatBytes: (value: number) => `${value} B`,
}));

vi.mock("recharts", async (importOriginal) => ({
  ...(await importOriginal<typeof import("recharts")>()),
  ResponsiveContainer: ({ children }: { children: ReactNode }) => children,
  ComposedChart: ({ data }: { data: unknown[] }) => (
    <div data-testid="storage-chart">{JSON.stringify(data)}</div>
  ),
}));

const usageOff = { status: "not_configured", scan_running_or_queued: false, guidance: "Off" };
const forecast = {
  sampled_at: "2026-08-26T05:00:00Z",
  current_total_bytes: 1_000,
  current_used_bytes: 900,
  current_free_bytes: 100,
  forecasts: [],
  recommended_window_days: null,
};
const usageReady = {
  status: "ready",
  scan_running_or_queued: false,
  captured_at: "2026-08-26T17:00:00Z",
  layout: "unraid_disks",
  layout_note: "Each disk was measured directly.",
  excluded_shares: [],
  total_bytes: 700,
  file_count: 12,
  unreadable_directories: 0,
  volumes: [],
  share_count: 2,
  shares: [
    {
      name: "downloads", bytes: 400, file_count: 8, array_bytes: 390, pool_bytes: 10,
      single_link_bytes: 350, hardlinked_bytes: 50, counted_elsewhere_bytes: 25, folder_count: 1,
      categories: [{ category: "disk_image", bytes: 33 }],
      folders: [{ name: "complete", bytes: 380, file_count: 7 }], folders_truncated: false,
    },
    {
      name: "media", bytes: 300, file_count: 4, array_bytes: 300, pool_bytes: 0,
      single_link_bytes: 250, hardlinked_bytes: 50, counted_elsewhere_bytes: 0, folder_count: 0,
      categories: [], folders: [], folders_truncated: false,
    },
  ],
  hardlinks: {
    linked_file_count: 2, extra_link_bytes: 45,
    share_pairs: [{ shares: ["downloads", "media"], file_count: 2, shared_bytes: 45 }], truncated: false,
  },
  possible_duplicates: {
    file_count: 3, extra_bytes: 120,
    share_pairs: [{ shares: ["downloads", "media"], size_matches: 3, extra_bytes: 120 }],
    examples: [{ file_bytes: 40, locations: ["downloads/complete", "media/Movies"] }], truncated: false,
  },
  largest_files: [{ location: "media/TV", category: "video", bytes: 77 }],
  evidence_note: "single_link_bytes is data with no hardlink.",
  array_bytes: 690,
  pool_bytes: 10,
  array_used_bytes: 900,
  array_unaccounted_bytes: 210,
};
const renderPage = () => render(<StoragePage />, { wrapper: MemoryRouter });
const item = {
  id: "a".repeat(20), name: "Movie.2020.Release", titles: ["Movie"], safe: true, in_qbittorrent: true,
  reclaimable_bytes: 40, file_count: 2, seeding_days: 45, ratio: 1.5, reasons: ["Copied."],
};
const cleanupReady = {
  status: "ready", plex: "not_configured", plex_note: "Plex is not connected.",
  safe: { count: 2, bytes: 70 }, review: { count: 1, bytes: 9 },
  review_reasons: [{ reason: "No import record.", count: 1, bytes: 9 }],
  safe_items: [item, { ...item, id: "b".repeat(20), name: "Other.Release", reclaimable_bytes: 30 }],
  review_items: [{ ...item, id: "c".repeat(20), name: "Unknown.Release", safe: false, reclaimable_bytes: 9 }],
};
const mockCleanup = (command: () => Promise<unknown>, extra: object = {}) =>
  vi.mocked(api).mockImplementation((path: string) => {
    if (path === "/api/storage/usage") return Promise.resolve(usageReady);
    if (path === "/api/storage/downloads") return Promise.resolve({ ...cleanupReady, ...extra });
    if (path === "/api/storage/downloads/command") return command();
    if (path === "/api/storage/forecast") return Promise.resolve(forecast);
    return Promise.resolve([]);
  });
const mockUsage = (usage: () => Promise<unknown>) =>
  vi.mocked(api).mockImplementation((path: string) => {
    if (path === "/api/storage/usage") return usage();
    if (path === "/api/storage/downloads") {
      return Promise.resolve({ status: "not_configured", guidance: "Add qBittorrent." });
    }
    if (path === "/api/storage/forecast") return Promise.resolve(forecast);
    return Promise.resolve([]);
  });

describe("storage live telemetry", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.mocked(api).mockReset();
    clearLiveQueryCache();
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
  });

  it("refreshes forecast values at the slow UI interval", async () => {
    let forecastCalls = 0;
    vi.mocked(api).mockImplementation((path: string) => {
      if (path.startsWith("/api/storage/history")) {
        return Promise.resolve([
          {
            timestamp: "2026-08-26T05:00:00Z",
            total_bytes: 1_000,
            used_bytes: 900,
            free_bytes: 100,
            projected: false,
          },
        ]);
      }
      if (path === "/api/storage/pools") return Promise.resolve([]);
      if (path === "/api/storage/usage") return Promise.resolve(usageOff);
      forecastCalls += 1;
      const free = forecastCalls === 1 ? 100 : 80;
      return Promise.resolve({
        sampled_at: "2026-08-26T05:00:00Z",
        current_total_bytes: 1_000,
        current_used_bytes: 1_000 - free,
        current_free_bytes: free,
        forecasts: [],
        recommended_window_days: null,
      });
    });

    renderPage();
    await act(async () => undefined);
    expect(screen.getByText("100 B")).toBeVisible();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(SLOW_REFRESH_INTERVAL_MS);
    });
    expect(screen.getByText("80 B")).toBeVisible();
  });

  it("keeps future forecasts out of the 24-hour history when switching ranges", async () => {
    const history = [{
      timestamp: "2026-09-05T12:00:00Z",
      total_bytes: 1_000,
      used_bytes: 600,
      free_bytes: 400,
      projected: false,
    }];
    vi.mocked(api).mockImplementation((path: string) => {
      if (path.startsWith("/api/storage/history")) return Promise.resolve(history);
      if (path === "/api/storage/pools") return Promise.resolve([]);
      if (path === "/api/storage/usage") return Promise.resolve(usageOff);
      return Promise.resolve({
        sampled_at: history[0].timestamp,
        current_total_bytes: 1_000,
        current_used_bytes: 600,
        current_free_bytes: 400,
        forecasts: [{
          window_days: 30,
          bytes_per_day: 2,
          days_remaining: 200,
          exhaustion_date: "2027-03-24T12:00:00Z",
          confidence: "high",
          sample_count: 720,
        }],
        recommended_window_days: 30,
      });
    });
    renderPage();
    await act(async () => undefined);
    const chartData = () => JSON.parse(screen.getByTestId("storage-chart").textContent!);
    expect(chartData()).toHaveLength(13);

    fireEvent.click(screen.getByRole("button", { name: "24H" }));
    await act(async () => undefined);
    expect(api).toHaveBeenCalledWith("/api/storage/history?range=24h");
    expect(chartData()).toEqual(history);
    expect(screen.queryByText("Deterministic 30-day projection")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "7D" }));
    await act(async () => undefined);
    expect(chartData()).toHaveLength(13);
    expect(screen.getByText("Deterministic 30-day projection")).toBeVisible();
  });

  it("explains the storage scan and links to its settings while it is off", async () => {
    mockUsage(() => Promise.resolve(usageOff));
    renderPage();
    await act(async () => undefined);
    expect(screen.getByText(/The storage usage scan is off/)).toBeVisible();
    expect(screen.getByRole("link", { name: "Set up storage scan" }))
      .toHaveAttribute("href", "/settings#integrations");
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("shows shares, unaccounted array space and possible duplicates", async () => {
    mockUsage(() => Promise.resolve(usageReady));
    renderPage();
    await act(async () => undefined);
    const table = within(screen.getByRole("table", { name: "Space used by share" }));
    expect(table.getAllByRole("row")).toHaveLength(3);
    expect(table.getByRole("cell", { name: "350 B" })).toBeVisible();
    expect(screen.getByText(/Array disks: 690 B measured of 900 B used; 210 B not accounted for/)).toBeVisible();
    const duplicates = within(screen.getByRole("region", { name: "Possible duplicate copies" }));
    expect(duplicates.getByText(/contents were not compared/)).toBeVisible();
    expect(duplicates.getByText("downloads/complete · media/Movies")).toBeVisible();
    expect(screen.getByText(/“Not hardlinked” is data with no hardlink/)).toBeVisible();

    const toggle = table.getByRole("button", { name: "downloads" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(table.getByText("complete")).toBeVisible();
    expect(table.getByText("Disk images")).toBeVisible();
  });

  it("limits long share lists and never prints a negative unaccounted size", async () => {
    mockUsage(() => Promise.resolve({
      ...usageReady,
      array_unaccounted_bytes: -5,
      shares: Array.from({ length: 17 }, (_, index) => ({ ...usageReady.shares[1], name: `share${index}` })),
      possible_duplicates: { file_count: 0, extra_bytes: 0, share_pairs: [], examples: [], truncated: false },
    }));
    renderPage();
    await act(async () => undefined);
    expect(screen.getByText(/slightly more than the last array reading/)).toBeVisible();
    expect(screen.queryByText(/-5 B/)).not.toBeInTheDocument();
    expect(screen.queryByText("Possible duplicate copies")).not.toBeInTheDocument();
    expect(screen.getAllByRole("row")).toHaveLength(16);
    fireEvent.click(screen.getByRole("button", { name: "Show all 17 shares" }));
    expect(screen.getAllByRole("row")).toHaveLength(18);
  });

  it("keeps earlier results beside a scan failure", async () => {
    mockUsage(() => Promise.resolve({
      ...usageReady, status: "failed", failure: "The scan passed its file limit.", failure_share: "backups",
    }));
    renderPage();
    await act(async () => undefined);
    expect(screen.getByRole("alert")).toHaveTextContent(/file limit.*backups.*previous results/);
    expect(screen.getByRole("table")).toBeVisible();
  });

  it("contains a usage request failure to its own section with a retry", async () => {
    let calls = 0;
    mockUsage(() => {
      calls += 1;
      return calls === 1 ? Promise.reject(new Error("Usage unavailable")) : Promise.resolve(usageReady);
    });
    renderPage();
    await act(async () => undefined);
    expect(screen.getByRole("alert")).toHaveTextContent("Usage unavailable");
    expect(screen.getByText("100 B")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await act(async () => undefined);
    expect(screen.getByRole("table")).toBeVisible();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("creates a command only for the selected safe downloads", async () => {
    mockCleanup(() => Promise.resolve({
      commands: [{ kind: "qbittorrent", count: 1, bytes: 30, command: "bash safe" }], skipped: 1,
    }));
    renderPage();
    await act(async () => undefined);
    const create = screen.getByRole("button", { name: "Create delete command" });
    expect(create).toBeDisabled();
    expect(screen.getByText("Plex is not connected.")).toBeVisible();
    expect(screen.getAllByRole("checkbox")).toHaveLength(2);

    fireEvent.click(screen.getByRole("checkbox", { name: /Other\.Release/ }));
    fireEvent.click(create);
    await act(async () => undefined);
    expect(api).toHaveBeenCalledWith("/api/storage/downloads/command", {
      method: "POST",
      body: JSON.stringify({ ids: ["b".repeat(20)] }),
    });
    expect(screen.getByRole("textbox")).toHaveValue("bash safe");
    expect(screen.getByText(/1 download left out/)).toBeVisible();

    // A command must never stay on screen beside a different selection.
    fireEvent.click(screen.getByRole("button", { name: "Select all" }));
    expect(screen.getByText("2 downloads selected, 70 B")).toBeVisible();
    expect(screen.queryByRole("textbox")).toBeNull();
  });

  it("keeps leftovers apart, without selecting them all at once", async () => {
    mockCleanup(() => Promise.resolve({
      commands: [{ kind: "leftovers", count: 1, bytes: 50, command: "bash leftover" }], skipped: 0,
    }), {
      leftover: { count: 1, bytes: 50 },
      leftover_items: [{
        ...item, id: "d".repeat(20), name: "Show.S08", safe: false, in_qbittorrent: false,
        seeding_days: null, ratio: null, unchanged_days: 12, reclaimable_bytes: 50,
      }],
    });
    renderPage();
    await act(async () => undefined);
    fireEvent.click(screen.getByRole("button", { name: "Select all" }));
    const leftover = screen.getByRole("checkbox", { name: /Show\.S08.*Last changed 12 days/ });
    expect(leftover).not.toBeChecked();
    expect(screen.getAllByRole("button", { name: "Select all" })).toHaveLength(1);
    fireEvent.click(leftover);
    fireEvent.click(screen.getAllByRole("button", { name: "Create delete command" })[1]);
    await act(async () => undefined);
    expect(api).toHaveBeenCalledWith("/api/storage/downloads/command", {
      method: "POST",
      body: JSON.stringify({ ids: ["d".repeat(20)] }),
    });
    expect(screen.getByText("These may be your only copies.")).toBeVisible();
    expect(screen.getByRole("textbox")).toHaveValue("bash leftover");
  });

  it("explains why a delete command could not be created", async () => {
    mockCleanup(() => Promise.reject(new Error("Run Scan now first")));
    renderPage();
    await act(async () => undefined);
    fireEvent.click(screen.getByRole("button", { name: "Select all" }));
    fireEvent.click(screen.getByRole("button", { name: "Create delete command" }));
    await act(async () => undefined);
    expect(screen.getByRole("alert")).toHaveTextContent("Run Scan now first");
  });
});
