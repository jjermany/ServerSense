import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api";
import {
  LIVE_REFRESH_INTERVAL_MS,
  clearLiveQueryCache,
} from "../hooks/useLiveQuery";
import AlertsPage from "./AlertsPage";

vi.mock("../api", () => ({ api: vi.fn() }));

describe("AlertsPage", () => {
  beforeEach(() => {
    vi.mocked(api).mockReset();
    clearLiveQueryCache();
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
  });

  it("shows newly recorded alerts on the live refresh interval", async () => {
    vi.useFakeTimers();
    const newAlert = {
      id: 41,
      type: "container_stopped",
      severity: "warning",
      title: "Container stopped",
      message: "Plex has remained stopped.",
      created_at: "2026-08-18T12:00:00Z",
      active: true,
      acknowledged_at: null,
    };
    vi.mocked(api).mockResolvedValueOnce([]).mockResolvedValueOnce([newAlert]);

    render(
      <MemoryRouter>
        <AlertsPage />
      </MemoryRouter>,
    );
    await act(async () => undefined);
    expect(screen.getByText("No alerts have been recorded.")).toBeVisible();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(LIVE_REFRESH_INTERVAL_MS);
    });
    expect(screen.getByText("Container stopped")).toBeVisible();
  });

  it("replaces the acknowledge button with the persisted acknowledgement", async () => {
    const activeAlert = {
      id: 42,
      type: "disk_temperature",
      severity: "warning",
      title: "Disk is hot",
      message: "Disk temperature is 52°C.",
      created_at: "2026-08-18T12:00:00Z",
      active: true,
      acknowledged_at: null,
    };
    vi.mocked(api)
      .mockResolvedValueOnce([activeAlert])
      .mockResolvedValueOnce({ ok: true })
      .mockResolvedValueOnce([
        { ...activeAlert, acknowledged_at: "2026-08-18T12:05:00Z" },
      ]);

    render(
      <MemoryRouter>
        <AlertsPage />
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole("button", { name: /acknowledge/i }));

    await waitFor(() => {
      expect(screen.queryByRole("button", { name: /acknowledge/i })).toBeNull();
      expect(screen.getByText(/^Acknowledged /)).toBeInTheDocument();
    });
    expect(api).toHaveBeenNthCalledWith(2, "/api/alerts/42/acknowledge", {
      method: "POST",
    });
  });

  it("dismisses an alert and removes it from the page", async () => {
    const alert = {
      id: 43,
      type: "storage_low",
      severity: "warning",
      title: "Storage is low",
      message: "Only 8% remains.",
      created_at: "2026-08-18T12:00:00Z",
      active: true,
      acknowledged_at: null,
    };
    vi.mocked(api).mockResolvedValueOnce([alert]).mockResolvedValueOnce({ ok: true });

    render(
      <MemoryRouter>
        <AlertsPage />
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole("button", { name: /dismiss/i }));

    await waitFor(() => {
      expect(screen.queryByText("Storage is low")).toBeNull();
      expect(screen.getByText("No alerts have been recorded.")).toBeInTheDocument();
    });
    expect(api).toHaveBeenNthCalledWith(2, "/api/alerts/43/dismiss", {
      method: "POST",
    });
  });

  const base = {
    type: "disk_temperature",
    severity: "warning",
    message: "Details",
    created_at: "2026-08-18T12:00:00Z",
    acknowledged_at: null,
  };

  it("filters alerts by status and severity", async () => {
    vi.mocked(api).mockResolvedValue([
      { ...base, id: 1, title: "Hot disk", active: true },
      { ...base, id: 2, title: "Array low", severity: "critical", active: true },
      { ...base, id: 3, title: "Old stop", active: false, resolved_at: "2026-08-18T13:00:00Z" },
    ]);
    render(<MemoryRouter><AlertsPage /></MemoryRouter>);

    expect(await screen.findByText("Old stop")).toBeVisible();
    expect(screen.getByText(/· Resolved /)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Active (2)" }));
    expect(screen.queryByText("Old stop")).toBeNull();
    fireEvent.change(screen.getByLabelText("Severity"), { target: { value: "critical" } });
    expect(screen.getByText("Array low")).toBeVisible();
    expect(screen.queryByText("Hot disk")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Resolved (1)" }));
    expect(screen.getByText("No alerts match these filters.")).toBeVisible();
  });

  it("acknowledges every open alert at once", async () => {
    vi.mocked(api).mockImplementation((path: string) =>
      Promise.resolve(path === "/api/alerts/acknowledge-all" ? { acknowledged: 2 } : [
        { ...base, id: 1, title: "Hot disk", active: true },
        { ...base, id: 2, title: "Array low", active: true },
      ]),
    );
    render(<MemoryRouter><AlertsPage /></MemoryRouter>);

    fireEvent.click(await screen.findByRole("button", { name: "Acknowledge all (2)" }));
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith("/api/alerts/acknowledge-all", { method: "POST" }),
    );
  });

  it("restores a dismissed alert from the undo notice", async () => {
    const alert = { ...base, id: 7, title: "Hot disk", active: true };
    vi.mocked(api).mockImplementation((path: string) => {
      if (path === "/api/alerts") return Promise.resolve([alert]);
      return Promise.resolve(alert);
    });
    render(<MemoryRouter><AlertsPage /></MemoryRouter>);

    fireEvent.click(await screen.findByRole("button", { name: /dismiss/i }));
    fireEvent.click(await screen.findByRole("button", { name: "Undo" }));
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith("/api/alerts/7/restore", { method: "POST" }),
    );
    expect(await screen.findByText("Hot disk")).toBeVisible();
  });
});
