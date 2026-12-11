import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api";
import SensePage from "./SensePage";

vi.mock("../api", () => ({ api: vi.fn() }));

describe("SENSE requests", () => {
  beforeEach(() => {
    // Call history must not leak between tests.
    vi.mocked(api).mockClear();
    vi.mocked(api).mockResolvedValue([]);
  });

  afterEach(() => {
    cleanup();
    window.sessionStorage.clear();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("keeps the assistant prompt out of credential autofill", async () => {
    render(<SensePage />);
    const prompt = await screen.findByPlaceholderText(/Ask about telemetry or request deeper analysis/);
    expect(prompt).toHaveAttribute("autocomplete", "off");
    expect(prompt).toHaveAttribute("data-1p-ignore", "true");
    expect(prompt).toHaveAttribute("data-lpignore", "true");
    expect(prompt).toHaveAttribute("data-bwignore", "true");
  });

  it("stops the active backend request without saving a partial answer", async () => {
    const encoder = new TextEncoder();
    const fetchMock = vi.fn((path: string | URL | Request, init?: RequestInit) => {
      if (String(path).includes("/api/ai/requests/")) {
        return Promise.resolve(
          new Response(JSON.stringify({ cancelled: true }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      let streamController: ReadableStreamDefaultController<Uint8Array>;
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          streamController = controller;
          controller.enqueue(
            encoder.encode(
              'event: activity\ndata: {"message":"Checking storage…","request_id":"request-123"}\n\n',
            ),
          );
        },
      });
      init?.signal?.addEventListener("abort", () => {
        streamController.error(new DOMException("Stopped", "AbortError"));
      });
      return Promise.resolve(
        new Response(stream, {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<SensePage />);
    fireEvent.click(
      await screen.findByRole("button", {
        name: "How long until I run out of storage?",
      }),
    );

    fireEvent.click(await screen.findByRole("button", { name: "Stop response" }));

    expect(await screen.findByText("Request stopped. The model server may take up to a minute to stop.")).toBeInTheDocument();
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/ai/requests/request-123",
        expect.objectContaining({ method: "DELETE" }),
      ),
    );
  });

  it("keeps streaming after the long-running threshold and allows notification control", async () => {
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    const encoder = new TextEncoder();
    let streamController: ReadableStreamDefaultController<Uint8Array> | undefined;
    let requestSignal: AbortSignal | null | undefined;
    let backgrounded = false;
    vi.mocked(api).mockImplementation((path) => {
      if (path === "/api/ai/jobs/job-456/notification") {
        return Promise.resolve({ id: "job-456", notify_on_completion: false });
      }
      if (path === "/api/ai/jobs") {
        return Promise.resolve(backgrounded ? [{
          id: "job-456",
          conversation_id: 4,
          status: "streaming",
          model: "test-model",
          partial_response: "",
          backgrounded: true,
          notify_on_completion: true,
        }] : []);
      }
      if (path === "/api/ai/notifications") {
        return Promise.resolve({ unread: 0, items: [] });
      }
      return Promise.resolve([]);
    });
    const fetchMock = vi.fn((_path: string | URL | Request, init?: RequestInit) => {
      requestSignal = init?.signal;
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          streamController = controller;
          backgrounded = true;
          controller.enqueue(
            encoder.encode(
              'event: backgrounded\ndata: {"message":"SENSE AI is still working.","job_id":"job-456","request_id":"job-456","conversation_id":4,"notify_on_completion":true}\n\n',
            ),
          );
        },
      });
      return Promise.resolve(
        new Response(stream, {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<SensePage />);
    fireEvent.click(
      await screen.findByRole("button", {
        name: "How long until I run out of storage?",
      }),
    );

    expect((await screen.findAllByText("SENSE AI is still working.")).length).toBeGreaterThan(0);
    await waitFor(() => expect(api).toHaveBeenCalledWith("/api/ai/jobs/job-456/viewer", {
      method: "POST", body: expect.stringContaining('"visible":true'),
    }));
    visibility.mockReturnValue("hidden");
    fireEvent(document, new Event("visibilitychange"));
    await waitFor(() => expect(api).toHaveBeenCalledWith("/api/ai/jobs/job-456/viewer", {
      method: "POST", body: expect.stringContaining('"visible":false'),
    }));
    visibility.mockReturnValue("visible");
    fireEvent(document, new Event("visibilitychange"));
    expect(requestSignal?.aborted).toBe(false);
    const notifyControls = screen.getAllByRole("checkbox", { name: "Notify me when complete" });
    expect(notifyControls).toHaveLength(1);
    const [notify] = notifyControls;
    fireEvent.click(notify);
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith("/api/ai/jobs/job-456/notification", {
        method: "PATCH",
        body: JSON.stringify({ notify_on_completion: false }),
      }),
    );

    if (!streamController) throw new Error("Expected the response stream to be initialized");
    streamController.enqueue(
      encoder.encode(
        'event: message\ndata: {"message":"Finished after the threshold.","job_id":"job-456","source":"sense_ai","model":"test-model"}\n\n',
      ),
    );
    streamController.close();
    expect(await screen.findByText("Finished after the threshold.")).toBeInTheDocument();
    expect(requestSignal?.aborted).toBe(false);
  });

  it("keeps a durable job running when the live response connection is lost", async () => {
    let jobSubmitted = false;
    const activeJob = {
      id: "detached-job",
      conversation_id: 9,
      user_message_id: 90,
      status: "analyzing",
      model: "test-model",
      partial_response: "",
      backgrounded: true,
      notify_on_completion: true,
    };
    vi.mocked(api).mockImplementation((path) => {
      if (path === "/api/ai/jobs") return Promise.resolve(jobSubmitted ? [activeJob] : []);
      if (path === "/api/ai/notifications") {
        return Promise.resolve({ unread: 0, items: [] });
      }
      return Promise.resolve([]);
    });
    const encoder = new TextEncoder();
    vi.stubGlobal("fetch", vi.fn(() => {
      jobSubmitted = true;
      let reads = 0;
      return Promise.resolve({
        ok: true,
        body: {
          getReader: () => ({
            read: () => {
              reads += 1;
              if (reads === 1) {
                return Promise.resolve({
                  done: false,
                  value: encoder.encode(
                    'event: status\ndata: {"message":"Analyzing","request_id":"detached-job","conversation_id":9,"status":"analyzing"}\n\n',
                  ),
                });
              }
              return Promise.reject(new TypeError("network error"));
            },
          }),
        },
      } as Response);
    }));

    render(<SensePage />);
    fireEvent.click(
      await screen.findByRole("button", { name: "What changed on my server today?" }),
    );

    expect(await screen.findByText(/live response connection was interrupted/)).toBeInTheDocument();
    expect(screen.queryByText(/I couldn't complete that request/)).not.toBeInTheDocument();
    expect(screen.getByText("SENSE AI is still working.")).toBeInTheDocument();
  });

  it("hides a superseded failure after its retry is accepted", async () => {
    const failedJob = {
      id: "failed-job",
      conversation_id: 7,
      user_message_id: 42,
      status: "failed",
      model: "test-model",
      partial_response: "",
      backgrounded: false,
      notify_on_completion: true,
      error: "The provider timed out.",
    };
    const retriedJob = {
      ...failedJob,
      id: "retry-job",
      status: "analyzing",
      error: "",
    };
    let jobRows = [failedJob];
    vi.mocked(api).mockImplementation((path, options) => {
      if (path === "/api/ai/conversations") {
        return Promise.resolve([
          { id: 7, title: "Server changes", updated_at: "2026-09-04T12:00:00Z" },
        ]);
      }
      if (path === "/api/ai/conversations/7") {
        return Promise.resolve({
          id: 7,
          messages: [{ id: 42, role: "user", content: "What changed?", source: "user" }],
        });
      }
      if (path === "/api/ai/jobs/failed-job/retry" && options?.method === "POST") {
        jobRows = [retriedJob, failedJob];
        return Promise.resolve(retriedJob);
      }
      if (path === "/api/ai/jobs") return Promise.resolve(jobRows);
      if (path === "/api/ai/notifications") {
        return Promise.resolve({ unread: 0, items: [] });
      }
      return Promise.resolve([]);
    });

    render(<SensePage />);
    fireEvent.click(await screen.findByRole("button", { name: /^Server changes/i }));
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));

    expect(await screen.findByText(/SENSE AI .* analyzing/)).toBeInTheDocument();
    expect(screen.queryByText("The provider timed out.")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
  });

  it("pins elapsed time to ongoing and completed SENSE messages", async () => {
    // SQLite-backed API timestamps are UTC but can arrive without an explicit Z.
    const startedAt = new Date(Date.now() - 65_000).toISOString().replace(/Z$/, "");
    vi.mocked(api).mockImplementation((path) => {
      if (path === "/api/ai/conversations") {
        return Promise.resolve([
          { id: 8, title: "Timing", updated_at: "2026-09-04T12:00:00Z" },
        ]);
      }
      if (path === "/api/ai/conversations/8") {
        return Promise.resolve({
          id: 8,
          messages: [
            { id: 80, role: "user", content: "First question", source: "user" },
            {
              id: 81,
              role: "assistant",
              content: "Completed answer",
              source: "sense_ai",
              model: "test-model",
              elapsed_seconds: 12,
            },
          ],
        });
      }
      if (path === "/api/ai/jobs") {
        return Promise.resolve([
          {
            id: "active-job",
            conversation_id: 8,
            user_message_id: 82,
            status: "analyzing",
            model: "test-model",
            partial_response: "",
            backgrounded: false,
            notify_on_completion: true,
            started_at: startedAt,
          },
        ]);
      }
      if (path === "/api/ai/notifications") {
        return Promise.resolve({ unread: 0, items: [] });
      }
      return Promise.resolve([]);
    });

    render(<SensePage />);
    fireEvent.click(await screen.findByRole("button", { name: /^Timing/i }));

    expect(await screen.findByText(/SENSE AI .* Elapsed 12s/)).toBeInTheDocument();
    expect(screen.getByText(/Elapsed 1m [4-7]s/)).toBeInTheDocument();
  });

  it("collapses conversation history behind a mobile-friendly toggle", async () => {
    vi.mocked(api).mockImplementation((path) => {
      if (path === "/api/ai/conversations") {
        return Promise.resolve([
          { id: 7, title: "Storage forecast", updated_at: "2026-08-26T00:00:00Z" },
        ]);
      }
      if (path === "/api/ai/notifications") {
        return Promise.resolve({ unread: 0, items: [] });
      }
      return Promise.resolve([]);
    });

    render(<SensePage />);
    const toggle = await screen.findByRole("button", { name: /CONVERSATIONS/i });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
  });

  it("automatically dismisses only notifications whose answer is visible", async () => {
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    vi.mocked(api).mockImplementation((path) => {
      if (path === "/api/ai/conversations") return Promise.resolve([
        { id: 7, title: "Storage forecast", updated_at: "2026-08-26T00:00:00Z" },
      ]);
      if (path === "/api/ai/conversations/7") return Promise.resolve({
        id: 7, messages: [{ id: 42, role: "assistant", content: "Storage is healthy" }],
      });
      if (path === "/api/ai/notifications") return Promise.resolve({ unread: 3, items: [
        { id: 12, conversation_id: 7, message_id: 42, title: "Visible answer", read_at: null },
        { id: 13, conversation_id: 8, message_id: 43, title: "Other conversation", read_at: null },
        { id: 14, conversation_id: 7, message_id: 44, title: "Unloaded answer", read_at: null },
      ] });
      return Promise.resolve([]);
    });
    render(<SensePage />);
    fireEvent.click(await screen.findByRole("button", { name: /CONVERSATIONS/i }));
    fireEvent.click(await screen.findByText("Storage forecast"));
    await screen.findByText("Storage is healthy");
    expect(api).not.toHaveBeenCalledWith("/api/ai/notifications/12", { method: "DELETE" });
    visibility.mockReturnValue("visible");
    fireEvent(document, new Event("visibilitychange"));
    await waitFor(() => expect(api).toHaveBeenCalledWith("/api/ai/notifications/12", { method: "DELETE" }));
    expect(api).not.toHaveBeenCalledWith("/api/ai/notifications/13", expect.anything());
    expect(api).not.toHaveBeenCalledWith("/api/ai/notifications/14", expect.anything());
  });

  it("dismisses individual notifications", async () => {
    let notices = [{ id: 12, title: "Analysis complete", preview: "Ready", read_at: null }];
    vi.mocked(api).mockImplementation((path, options) => {
      if (path === "/api/ai/notifications" && options?.method === "DELETE") {
        notices = [];
        return Promise.resolve(undefined);
      }
      if (path === "/api/ai/notifications/12" && options?.method === "DELETE") {
        notices = [];
        return Promise.resolve(undefined);
      }
      if (path === "/api/ai/notifications") {
        return Promise.resolve({ unread: notices.length, items: notices });
      }
      return Promise.resolve([]);
    });

    render(<SensePage />);
    fireEvent.click(await screen.findByRole("button", { name: /Notifications/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Dismiss notification: Analysis complete" }));
    await waitFor(() => expect(api).toHaveBeenCalledWith("/api/ai/notifications/12", { method: "DELETE" }));
    expect(screen.queryByText("Analysis complete")).not.toBeInTheDocument();
  });

  it("deletes a conversation and clears it when active", async () => {
    vi.stubGlobal("confirm", vi.fn(() => true));
    vi.mocked(api).mockImplementation((path, options) => {
      if (path === "/api/ai/conversations/7" && !options?.method) {
        return Promise.resolve({
          id: 7,
          messages: [{ role: "user", content: "Old question" }],
        });
      }
      if (path === "/api/ai/conversations") {
        return Promise.resolve([
          { id: 7, title: "Storage forecast", updated_at: "2026-08-26T00:00:00Z" },
        ]);
      }
      return Promise.resolve(undefined);
    });

    render(<SensePage />);
    fireEvent.click(
      await screen.findByRole("button", { name: /^Storage forecast/i }),
    );
    expect(await screen.findByText("Old question")).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: "Delete conversation: Storage forecast" }),
    );

    await waitFor(() =>
      expect(api).toHaveBeenCalledWith("/api/ai/conversations/7", { method: "DELETE" }),
    );
    expect(await screen.findByText("What would you like to understand?")).toBeInTheDocument();
  });

  it("follows the durable job when the live stream ends without a result", async () => {
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    let submitted = false;
    let completed = false;
    const job = {
      id: "eof-job",
      conversation_id: 9,
      user_message_id: 90,
      model: "test-model",
      partial_response: "",
      backgrounded: true,
      notify_on_completion: true,
    };
    vi.mocked(api).mockImplementation((path) => {
      if (path === "/api/ai/jobs") {
        if (!submitted) return Promise.resolve([]);
        return Promise.resolve([{ ...job, status: completed ? "completed" : "analyzing" }]);
      }
      if (path === "/api/ai/conversations/9") {
        return Promise.resolve({
          id: 9,
          messages: [
            { id: 90, role: "user", content: "What changed on my server today?", source: "user" },
            { id: 91, role: "assistant", content: "Durable answer loaded.", source: "sense_ai" },
          ],
        });
      }
      if (path === "/api/ai/notifications") return Promise.resolve({ unread: 0, items: [] });
      return Promise.resolve([]);
    });
    const encoder = new TextEncoder();
    vi.stubGlobal("fetch", vi.fn(() => {
      submitted = true;
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(encoder.encode(
            'event: status\ndata: {"message":"Analyzing","request_id":"eof-job","conversation_id":9,"status":"analyzing"}\n\n',
          ));
          controller.close();
        },
      });
      return Promise.resolve(new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } }));
    }));

    render(<SensePage />);
    fireEvent.click(await screen.findByRole("button", { name: "What changed on my server today?" }));

    expect(await screen.findByText(/live response connection was interrupted/)).toBeInTheDocument();
    expect(screen.queryByText(/I couldn't complete that request/)).not.toBeInTheDocument();
    completed = true;
    fireEvent(document, new Event("visibilitychange"));
    expect(await screen.findByText("Durable answer loaded.")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText("SENSE AI is still working.")).not.toBeInTheDocument());
    visibility.mockRestore();
  });

  it("loads a finished background job into the open conversation after returning to the page", async () => {
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    let completed = false;
    vi.mocked(api).mockImplementation((path) => {
      if (path === "/api/ai/conversations") {
        return Promise.resolve([{ id: 5, title: "Disk review", updated_at: "2026-09-04T12:00:00Z" }]);
      }
      if (path === "/api/ai/conversations/5") {
        return Promise.resolve({
          id: 5,
          messages: completed
            ? [
              { id: 50, role: "user", content: "Review my disks", source: "user" },
              { id: 51, role: "assistant", content: "Background answer arrived.", source: "sense_ai" },
            ]
            : [{ id: 50, role: "user", content: "Review my disks", source: "user" }],
        });
      }
      if (path === "/api/ai/jobs") {
        return Promise.resolve([{
          id: "background-job",
          conversation_id: 5,
          user_message_id: 50,
          status: completed ? "completed" : "analyzing",
          model: "test-model",
          partial_response: "",
          backgrounded: true,
          notify_on_completion: true,
        }]);
      }
      if (path === "/api/ai/notifications") return Promise.resolve({ unread: 0, items: [] });
      return Promise.resolve([]);
    });

    render(<SensePage />);
    // The conversation with the running job opens by itself and looks live.
    expect(await screen.findByText(/SENSE AI is analyzing…/)).toBeInTheDocument();
    expect(screen.getByText("Review my disks")).toBeInTheDocument();
    completed = true;
    fireEvent(document, new Event("visibilitychange"));
    expect(await screen.findByText("Background answer arrived.")).toBeInTheDocument();
    visibility.mockRestore();
  });

  it("shows a running job the same way after a reload and can stop it", async () => {
    window.sessionStorage.setItem("serversense.sense.conversation", "7");
    vi.mocked(api).mockImplementation((path) => {
      if (path === "/api/ai/conversations/7") {
        return Promise.resolve({
          id: 7,
          messages: [{ id: 70, role: "user", content: "Why is the array filling?", source: "user" }],
        });
      }
      if (path === "/api/ai/jobs") {
        return Promise.resolve([
          {
            id: "reloaded-job",
            conversation_id: 7,
            user_message_id: 70,
            status: "streaming",
            model: "test-model",
            partial_response: "Partial answer so far",
            backgrounded: true,
            notify_on_completion: false,
          },
          {
            id: "other-failure",
            conversation_id: 8,
            user_message_id: 80,
            status: "failed",
            model: "test-model",
            partial_response: "",
            backgrounded: false,
            notify_on_completion: false,
            error: "Old failure from another conversation",
          },
        ]);
      }
      if (path === "/api/ai/notifications") return Promise.resolve({ unread: 0, items: [] });
      return Promise.resolve([]);
    });

    render(<SensePage />);

    expect(await screen.findByText("Why is the array filling?")).toBeInTheDocument();
    expect(await screen.findByText("Partial answer so far")).toBeInTheDocument();
    expect(screen.getByText(/SENSE AI · Streaming/)).toBeInTheDocument();
    expect(screen.getByText("SENSE AI is still working.")).toBeInTheDocument();
    expect(screen.queryByText("Old failure from another conversation")).not.toBeInTheDocument();
    expect(screen.getByPlaceholderText(/Ask about telemetry or request deeper analysis/)).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Stop response" }));
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith("/api/ai/requests/reloaded-job", { method: "DELETE" }),
    );
  });

  it("keeps an earlier failed attempt beside its own question", async () => {
    window.sessionStorage.setItem("serversense.sense.conversation", "7");
    vi.mocked(api).mockImplementation((path) => {
      if (path === "/api/ai/conversations/7") {
        return Promise.resolve({
          id: 7,
          messages: [
            { id: 70, role: "user", content: "First question", source: "user" },
            { id: 72, role: "user", content: "Second question", source: "user" },
            { id: 73, role: "assistant", content: "Second answer", source: "sense_ai" },
          ],
        });
      }
      if (path === "/api/ai/jobs") {
        return Promise.resolve([{
          id: "first-failed",
          conversation_id: 7,
          user_message_id: 70,
          status: "failed",
          model: "test-model",
          partial_response: "",
          backgrounded: false,
          notify_on_completion: false,
          error: "First attempt failed",
        }]);
      }
      if (path === "/api/ai/notifications") return Promise.resolve({ unread: 0, items: [] });
      return Promise.resolve([]);
    });

    render(<SensePage />);

    const failure = await screen.findByText("First attempt failed");
    const second = screen.getByText("Second question");
    expect(failure.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("ignores a slower response for a conversation the user already left", async () => {
    let releaseFirst: (value: unknown) => void = () => undefined;
    vi.mocked(api).mockImplementation((path) => {
      if (path === "/api/ai/conversations") {
        return Promise.resolve([
          { id: 1, title: "First chat", updated_at: "2026-09-04T12:00:00Z" },
          { id: 2, title: "Second chat", updated_at: "2026-09-04T12:00:00Z" },
        ]);
      }
      if (path === "/api/ai/conversations/1") {
        return new Promise((resolve) => { releaseFirst = resolve; });
      }
      if (path === "/api/ai/conversations/2") {
        return Promise.resolve({ id: 2, messages: [{ id: 20, role: "user", content: "Second question" }] });
      }
      if (path === "/api/ai/notifications") return Promise.resolve({ unread: 0, items: [] });
      return Promise.resolve([]);
    });

    render(<SensePage />);
    fireEvent.click(await screen.findByRole("button", { name: /^First chat/i }));
    fireEvent.click(screen.getByRole("button", { name: /^Second chat/i }));
    expect(await screen.findByText("Second question")).toBeInTheDocument();
    releaseFirst({ id: 1, messages: [{ id: 10, role: "user", content: "First question" }] });
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(screen.queryByText("First question")).not.toBeInTheDocument();
    expect(screen.getByText("Second question")).toBeInTheDocument();
  });

  it("ignores a stale conversation list that resolves after a newer search", async () => {
    let releaseInitial: (value: unknown) => void = () => undefined;
    vi.mocked(api).mockImplementation((path) => {
      if (path === "/api/ai/conversations") {
        return new Promise((resolve) => { releaseInitial = resolve; });
      }
      if (path === "/api/ai/conversations?q=disk") {
        return Promise.resolve([{ id: 3, title: "Disk match", updated_at: "2026-09-04T12:00:00Z" }]);
      }
      if (path === "/api/ai/notifications") return Promise.resolve({ unread: 0, items: [] });
      return Promise.resolve([]);
    });

    render(<SensePage />);
    fireEvent.change(screen.getByLabelText("Search conversations"), { target: { value: "disk" } });
    expect(await screen.findByText("Disk match")).toBeInTheDocument();
    releaseInitial([{ id: 4, title: "Unfiltered chat", updated_at: "2026-09-04T12:00:00Z" }]);
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(screen.queryByText("Unfiltered chat")).not.toBeInTheDocument();
  });

  it("detaches the live stream on unmount without cancelling the durable job", async () => {
    let requestSignal: AbortSignal | null | undefined;
    const fetchMock = vi.fn((_path: string | URL | Request, init?: RequestInit) => {
      requestSignal = init?.signal;
      const encoder = new TextEncoder();
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(encoder.encode(
            'event: activity\ndata: {"message":"Queued","request_id":"keep-job","conversation_id":3}\n\n',
          ));
        },
      });
      return Promise.resolve(new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } }));
    });
    vi.stubGlobal("fetch", fetchMock);

    const view = render(<SensePage />);
    fireEvent.click(await screen.findByRole("button", { name: "Which disk is hottest?" }));
    await screen.findByRole("button", { name: "Stop response" });
    view.unmount();
    expect(requestSignal?.aborted).toBe(true);
    expect(fetchMock).not.toHaveBeenCalledWith(
      expect.stringContaining("/api/ai/requests/"),
      expect.anything(),
    );
    expect(api).not.toHaveBeenCalledWith(
      expect.stringContaining("/api/ai/requests/"),
      expect.anything(),
    );
  });

  it("shows an inline error when retrying a failed job is rejected", async () => {
    vi.mocked(api).mockImplementation((path, options) => {
      if (path === "/api/ai/jobs/failed-job/retry" && options?.method === "POST") {
        return Promise.reject(new Error("Retry limit reached"));
      }
      if (path === "/api/ai/conversations") {
        return Promise.resolve([{ id: 7, title: "Server changes", updated_at: "2026-09-04T12:00:00Z" }]);
      }
      if (path === "/api/ai/conversations/7") {
        return Promise.resolve({ id: 7, messages: [{ id: 42, role: "user", content: "What changed?" }] });
      }
      if (path === "/api/ai/jobs") {
        return Promise.resolve([{
          id: "failed-job",
          conversation_id: 7,
          user_message_id: 42,
          status: "failed",
          model: "test-model",
          partial_response: "",
          backgrounded: false,
          notify_on_completion: true,
          error: "The provider timed out.",
        }]);
      }
      if (path === "/api/ai/notifications") return Promise.resolve({ unread: 0, items: [] });
      return Promise.resolve([]);
    });

    render(<SensePage />);
    fireEvent.click(await screen.findByRole("button", { name: /^Server changes/i }));
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Retry limit reached");
    expect(screen.getByRole("button", { name: "Retry" })).toBeEnabled();
  });
});
