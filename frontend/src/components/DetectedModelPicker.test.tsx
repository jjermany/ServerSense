import { StrictMode } from "react";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api } from "../api";
import DetectedModelPicker from "./DetectedModelPicker";

vi.mock("../api", () => ({ api: vi.fn() }));

beforeEach(() => {
  vi.mocked(api).mockReset();
  vi.mocked(api).mockImplementation((_path: string, options?: RequestInit) =>
    options?.signal?.aborted
      ? Promise.reject(new DOMException("Aborted", "AbortError"))
      : Promise.resolve({ models: [{ id: "qwen3.5:4b" }, { id: "gpt-oss:20b" }] }),
  );
});
afterEach(cleanup);

it("still detects models after React StrictMode's development remount", async () => {
  render(
    <StrictMode>
      <label htmlFor="model">Model</label>
      <DetectedModelPicker
        id="model"
        name="model"
        target="primary"
        provider="ollama"
        value="qwen3.5:4b"
        onChange={() => undefined}
        savedConnectionKey="ollama|http://ollama:11434"
      />
    </StrictMode>,
  );

  const picker = await screen.findByRole("combobox", { name: "Model" });
  expect(picker).toHaveValue("qwen3.5:4b");
  expect(screen.getByRole("option", { name: "gpt-oss:20b" })).toBeInTheDocument();
  expect(screen.queryByText("Detecting models…")).toBeNull();
});
