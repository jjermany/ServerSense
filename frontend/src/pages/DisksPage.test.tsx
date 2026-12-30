import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api";
import { SLOW_REFRESH_INTERVAL_MS } from "../hooks/useLiveQuery";
import type { Disk } from "../types";
import DiskDetailsPage from "./DiskDetailsPage";
import DisksPage from "./DisksPage";

vi.mock("../api", () => ({
  api: vi.fn(),
  formatBytes: (value: number) => `${value} B`,
}));

const disk = (temperature: number): Disk => ({
  id: "disk-1",
  sampled_at: "2026-08-26T05:00:00Z",
  name: "Disk 1",
  role: "data",
  manufacturer: "Example",
  model: "Model",
  serial: "SERIAL",
  interface: "SATA",
  total_bytes: 1_000,
  used_bytes: 500,
  temperature_c: temperature,
  smart_status: "healthy",
  smart_attributes: {},
});

describe("disk live telemetry", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.mocked(api).mockReset();
    window.localStorage.clear();
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
  });

  it("refreshes the disk inventory at the slow UI interval", async () => {
    vi.mocked(api)
      .mockResolvedValueOnce([disk(38)])
      .mockResolvedValueOnce([disk(42)]);
    render(
      <MemoryRouter>
        <DisksPage />
      </MemoryRouter>,
    );
    await act(async () => undefined);
    expect(screen.getByText("38°C")).toBeVisible();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(SLOW_REFRESH_INTERVAL_MS);
    });
    expect(screen.getByText("42°C")).toBeVisible();
  });

  it("groups drives into array, pools, cache and flash", async () => {
    const drive = (name: string, role: string) => ({ ...disk(38), id: name, name, role });
    vi.mocked(api).mockResolvedValueOnce([
      drive("flash", "boot"), drive("cache2", "pool"), drive("disk10", "data"), drive("nvme", "pool"),
      drive("cache", "pool"), drive("disk2", "data"), drive("parity", "parity"),
    ]);
    render(
      <MemoryRouter>
        <DisksPage />
      </MemoryRouter>,
    );
    await act(async () => undefined);
    const groups = screen.getAllByRole("region").slice(1).map((region) =>
      [
        within(region).getByRole("heading").textContent,
        ...[...region.querySelectorAll(".disk-line-name b")].map((name) => name.textContent),
      ],
    );
    expect(groups).toEqual([
      ["Array", "parity", "disk2", "disk10"],
      ["Pools", "nvme"],
      ["Cache", "cache", "cache2"],
      ["Flash", "flash"],
    ]);
  });

  it("calls out drives that need attention, but not unreported ones", async () => {
    vi.mocked(api).mockResolvedValueOnce([
      { ...disk(38), id: "a", name: "disk1" },
      { ...disk(44), id: "b", name: "disk2", smart_attributes: { reallocated_sectors: 2 } },
      { ...disk(40), id: "c", name: "disk3", smart_status: "critical" },
      { ...disk(30), id: "d", name: "flash", role: "boot", smart_status: "unknown" },
    ]);
    render(
      <MemoryRouter>
        <DisksPage />
      </MemoryRouter>,
    );
    await act(async () => undefined);
    const attention = screen.getByRole("region", { name: "Needs attention" });
    expect(within(attention).getAllByRole("link")).toHaveLength(2);
    expect(within(attention).getByText("2 reallocated sectors")).toBeVisible();
    expect(within(attention).getByText("SMART reports critical")).toBeVisible();
    const summary = screen.getByRole("region", { name: "Disk summary" });
    expect(summary).toHaveTextContent("Healthy1 of 4Needs attention2Hottest44° · disk2");
  });

  it("opens a group like a deck and remembers it", async () => {
    vi.mocked(api).mockResolvedValue([disk(38)]);
    const page = (
      <MemoryRouter>
        <DisksPage />
      </MemoryRouter>
    );
    render(page);
    await act(async () => undefined);
    const deck = () => screen.getByRole("button", { name: "Array" });
    const cards = () => document.getElementById("disk-deck-array");
    expect(deck()).toHaveAttribute("aria-expanded", "false");
    expect(cards()).toHaveAttribute("inert");
    fireEvent.click(deck());
    expect(deck()).toHaveAttribute("aria-expanded", "true");
    expect(cards()).not.toHaveAttribute("inert");

    cleanup();
    render(page);
    await act(async () => undefined);
    expect(deck()).toHaveAttribute("aria-expanded", "true");
  });

  it("shows no empty groups", async () => {
    vi.mocked(api).mockResolvedValueOnce([disk(38)]);
    render(
      <MemoryRouter>
        <DisksPage />
      </MemoryRouter>,
    );
    await act(async () => undefined);
    expect(screen.getAllByRole("region").map((region) => region.getAttribute("aria-label"))).toEqual([
      "Disk summary",
      null,
    ]);
  });

  it("refreshes disk details at the slow UI interval", async () => {
    vi.mocked(api)
      .mockResolvedValueOnce({ ...disk(38), temperature_history: [] })
      .mockResolvedValueOnce({ ...disk(42), temperature_history: [] });
    render(
      <MemoryRouter initialEntries={["/disks/disk-1"]}>
        <Routes>
          <Route path="/disks/:diskId" element={<DiskDetailsPage />} />
        </Routes>
      </MemoryRouter>,
    );
    await act(async () => undefined);
    expect(screen.getByText("38°C")).toBeVisible();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(SLOW_REFRESH_INTERVAL_MS);
    });
    expect(screen.getByText("42°C")).toBeVisible();
  });

  it("shows power-on time as an age, with the reported hours on the details page", async () => {
    const aged = { ...disk(38), smart_attributes: { power_on_hours: 43_812 } };
    const hours = (43_812).toLocaleString();
    vi.mocked(api).mockResolvedValueOnce([aged]);
    const list = render(
      <MemoryRouter>
        <DisksPage />
      </MemoryRouter>,
    );
    await act(async () => undefined);
    expect(screen.getByText("5.0 years on")).toBeVisible();
    list.unmount();

    vi.mocked(api).mockResolvedValueOnce({ ...aged, temperature_history: [] });
    render(
      <MemoryRouter initialEntries={["/disks/disk-1"]}>
        <Routes>
          <Route path="/disks/:diskId" element={<DiskDetailsPage />} />
        </Routes>
      </MemoryRouter>,
    );
    await act(async () => undefined);
    expect(screen.getByText("5.0 years")).toBeVisible();
    expect(screen.getByText(`${hours} hours, reported by SMART`)).toBeVisible();
  });

  it("shows a dash when SMART reports no power-on hours", async () => {
    vi.mocked(api).mockResolvedValueOnce({ ...disk(38), temperature_history: [] });
    render(
      <MemoryRouter initialEntries={["/disks/disk-1"]}>
        <Routes>
          <Route path="/disks/:diskId" element={<DiskDetailsPage />} />
        </Routes>
      </MemoryRouter>,
    );
    await act(async () => undefined);
    expect(screen.getByText("Not reported by SMART")).toBeVisible();
  });
});
