import { afterEach, describe, expect, it, vi } from "vitest";
import { API_REQUEST_TIMEOUT_MS, LONG_API_REQUEST_TIMEOUT_MS, SESSION_EXPIRED_EVENT, api, formatBytes, requestTimeoutMs } from "./api";

afterEach(() => vi.unstubAllGlobals());

describe("formatBytes", () => {
  it("formats decimal storage units consistently", () => {
    expect(formatBytes(4_070_000_000_000, 2)).toBe("4.07 TB");
    expect(formatBytes(620_000_000_000)).toBe("620.0 GB");
    expect(formatBytes(-846_702_280_547)).toBe("-846.7 GB");
  });
});

describe("api", () => {
  it("keeps the timeout active while the response body is loading", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", vi.fn((_path: string, options: RequestInit) =>
      Promise.resolve({
        ok: true,
        status: 200,
        json: () => new Promise((_resolve, reject) => {
          options.signal?.addEventListener("abort", () =>
            reject(new DOMException("Aborted", "AbortError")),
          );
        }),
      }),
    ));
    try {
      const request = expect(api("/api/dashboard")).rejects.toThrow(
        "Server did not respond in time",
      );
      await vi.advanceTimersByTimeAsync(API_REQUEST_TIMEOUT_MS);
      await request;
    } finally {
      vi.useRealTimers();
    }
  });

  it("bypasses browser caches for live API reads", async () => {
    const fetch = vi.fn().mockResolvedValue({ ok: true, status: 204 });
    vi.stubGlobal("fetch", fetch);

    await api("/api/dashboard");

    expect(fetch).toHaveBeenCalledWith(
      "/api/dashboard",
      expect.objectContaining({ cache: "no-store" }),
    );
  });

  it("exposes response status for authentication decisions", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: false,
        status: 401,
        json: vi.fn().mockResolvedValue({ detail: "Authentication required" }),
      }),
    );

    await expect(api("/api/auth/me")).rejects.toEqual(
      expect.objectContaining({
        message: "Authentication required",
        name: "ApiError",
        status: 401,
      }),
    );
  });

  it("aborts a request that does not complete", async () => {
    vi.useFakeTimers();
    const fetch = vi.fn((_path: string, options: RequestInit) =>
      new Promise((_resolve, reject) => {
        options.signal?.addEventListener("abort", () =>
          reject(new DOMException("Aborted", "AbortError")),
        );
      }),
    );
    vi.stubGlobal("fetch", fetch);

    const request = expect(api("/api/dashboard")).rejects.toThrow(
      "Server did not respond in time",
    );
    await vi.advanceTimersByTimeAsync(API_REQUEST_TIMEOUT_MS);
    await request;
    vi.useRealTimers();
  });
  it("signals an expired session for non-auth requests only", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false, status: 401, json: () => Promise.resolve({ detail: "Not authenticated" }) }));
    const expired = vi.fn();
    window.addEventListener(SESSION_EXPIRED_EVENT, expired);
    try {
      await expect(api("/api/dashboard")).rejects.toThrow("Not authenticated");
      expect(expired).toHaveBeenCalledTimes(1);
      await expect(api("/api/auth/me")).rejects.toThrow("Not authenticated");
      expect(expired).toHaveBeenCalledTimes(1);
    } finally {
      window.removeEventListener(SESSION_EXPIRED_EVENT, expired);
    }
  });

  it("allows slow connection tests, model discovery and backups more time", () => {
    expect(requestTimeoutMs("/api/settings/ai/test?target=fallback")).toBe(LONG_API_REQUEST_TIMEOUT_MS);
    expect(requestTimeoutMs("/api/settings/ai/models")).toBe(LONG_API_REQUEST_TIMEOUT_MS);
    expect(requestTimeoutMs("/api/settings/ai/codex/models")).toBe(LONG_API_REQUEST_TIMEOUT_MS);
    expect(requestTimeoutMs("/api/integrations/3/test")).toBe(LONG_API_REQUEST_TIMEOUT_MS);
    expect(requestTimeoutMs("/api/system/backup")).toBe(LONG_API_REQUEST_TIMEOUT_MS);
    expect(requestTimeoutMs("/api/dashboard")).toBe(API_REQUEST_TIMEOUT_MS);
    expect(requestTimeoutMs("/api/storage/history?range=90d")).toBe(API_REQUEST_TIMEOUT_MS);
  });
});
