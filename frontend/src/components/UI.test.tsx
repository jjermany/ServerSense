import type { ReactElement } from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TimeZoneContext } from "../timeZoneContext";
import { Metric, StaleNotice, Status } from "./UI";

function renderInZone(ui: ReactElement, timeZone = "America/Chicago") {
  return render(
    <TimeZoneContext.Provider value={{ timeZone, setTimeZone: () => undefined }}>
      {ui}
    </TimeZoneContext.Provider>,
  );
}

describe("shared monitoring UI", () => {
  it("renders measured metric context", () => {
    render(<Metric label="Free storage" value="4.07 TB" detail="94.3% array used" />);
    expect(screen.getByText("4.07 TB")).toBeInTheDocument();
    expect(screen.getByText("94.3% array used")).toBeInTheDocument();
  });

  it("maps health states to accessible visible labels", () => {
    const { rerender } = render(<Status value="healthy" />);
    expect(screen.getByText("healthy")).toHaveClass("good");
    rerender(<Status value="warning" />);
    expect(screen.getByText("warning")).toHaveClass("warn");
  });
});

describe("stale data notice", () => {
  afterEach(() => {
    cleanup();
    vi.useRealTimers();
  });

  it("renders nothing while the latest refresh succeeded", () => {
    const { container } = renderInZone(
      <StaleNotice stale={false} lastUpdatedAt={Date.now()} onRetry={() => undefined} />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("shows the last successful fetch in the configured timezone with a 12-hour clock", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-08-26T21:00:00Z"));
    const onRetry = vi.fn();
    renderInZone(
      <StaleNotice
        stale
        lastUpdatedAt={Date.parse("2026-08-26T19:14:00Z")}
        onRetry={onRetry}
      />,
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      /^Updating failed — showing data from 2:14\sPM/,
    );
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(onRetry).toHaveBeenCalledOnce();
  });

  it("includes the date when the shown data is from an earlier day", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-08-27T15:00:00Z"));
    renderInZone(
      <StaleNotice
        stale
        lastUpdatedAt={Date.parse("2026-08-26T19:14:00Z")}
        onRetry={() => undefined}
      />,
    );
    expect(screen.getByRole("status")).toHaveTextContent(/Aug 26, 2026/);
    expect(screen.getByRole("status")).toHaveTextContent(/2:14\sPM/);
  });
});
