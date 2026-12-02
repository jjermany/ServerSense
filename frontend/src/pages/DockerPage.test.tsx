import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api";
import type { Container } from "../types";
import { clearLiveQueryCache, DOCKER_REFRESH_INTERVAL_MS } from "../hooks/useLiveQuery";
import DockerPage from "./DockerPage";

vi.mock("../api", () => ({
  api: vi.fn(),
  formatBytes: (value: number) => `${value} B`,
}));

const container = (status: string): Container => ({
  id: "container-1",
  name: "Plex",
  image: "plex:latest",
  status,
  health: null,
  uptime_seconds: 3600,
  last_state_change: null,
  cpu_percent: 2,
  memory_bytes: 512,
  restart_count: 0,
});

describe("Docker live telemetry", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    clearLiveQueryCache();
    vi.mocked(api).mockReset();
    vi.mocked(api).mockResolvedValue([container("running")]);
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
  });

  it("refreshes the visible table on the live polling interval", async () => {
    render(<DockerPage />);
    await act(async () => undefined);
    expect(screen.getByText("1 of 1 online")).toBeVisible();

    vi.mocked(api).mockResolvedValue([container("exited")]);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(DOCKER_REFRESH_INTERVAL_MS);
    });

    expect(screen.getByText("0 of 1 online")).toBeVisible();
    expect(api).toHaveBeenCalledTimes(2);
  });

  it("labels each value for stacked mobile rows and table semantics", async () => {
    render(<DockerPage />);
    await act(async () => undefined);
    const table = screen.getByRole("table", { name: "Containers" });
    expect(table).toBeVisible();
    expect(screen.getAllByRole("columnheader")).toHaveLength(6);
    expect(screen.getByText("1h").closest("[role=cell]")).toHaveAttribute(
      "data-label",
      "Uptime",
    );
  });

  it("keeps the last containers visible and offers a retry when a refresh fails", async () => {
    render(<DockerPage />);
    await act(async () => undefined);
    expect(screen.getByText("Plex")).toBeVisible();

    vi.mocked(api).mockRejectedValueOnce(new Error("Gateway timeout"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(DOCKER_REFRESH_INTERVAL_MS);
    });
    expect(screen.getByText("Plex")).toBeVisible();
    expect(screen.getByRole("status")).toHaveTextContent(/^Updating failed — showing data from/);

    vi.mocked(api).mockResolvedValue([container("running")]);
    await act(async () => {
      screen.getByRole("button", { name: "Retry" }).click();
    });
    expect(screen.queryByText(/Updating failed/)).not.toBeInTheDocument();
  });
});
