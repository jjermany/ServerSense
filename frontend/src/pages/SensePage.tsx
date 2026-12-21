import { nonCredentialInput } from "../autofill";
import { FormEvent, Fragment, useCallback, useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import {
  Bell,
  Bot,
  ChevronDown,
  Clock3,
  Pencil,
  RotateCcw,
  Search,
  Send,
  Server,
  Sparkles,
  Square,
  Trash2,
  User,
  X,
} from "lucide-react";
import { PageHeader } from "../components/UI";
import { api } from "../api";
import { formatDate, parseTimestamp } from "../timeFormat";
import { useTimeZone } from "../timeZoneContext";

type Message = {
  id?: number;
  role: "user" | "assistant";
  content: string;
  tools?: string[];
  model?: string | null;
  provider?: string | null;
  source?: "user" | "serversense" | "sense_ai";
  references?: { fallback_reason?: string | null };
  elapsed_seconds?: number | null;
  // Set on a local-only notice so the saved job card can replace it.
  job_id?: string;
};
type Conversation = { id: number; title: string; updated_at: string; summary?: string };
type Job = {
  id: string;
  conversation_id: number;
  user_message_id?: number;
  status: string;
  model: string;
  active_model?: string;
  active_provider?: string;
  fallback_reason?: string | null;
  partial_response: string;
  queue_position?: number | null;
  backgrounded: boolean;
  notify_on_completion: boolean;
  queue_wait_seconds?: number | null;
  time_to_first_token_seconds?: number | null;
  inference_seconds?: number | null;
  generated_tokens?: number | null;
  started_at?: string | null;
  first_token_at?: string | null;
  error?: string | null;
};
type Notice = {
  id: number;
  message_id?: number | null;
  title: string;
  preview: string;
  conversation_id?: number;
  read_at?: string | null;
};

const prompts = [
  "How long until I run out of storage?",
  "Which disk is hottest?",
  "Are all my Docker containers healthy?",
  "What changed on my server today?",
];
const OPEN_CONVERSATION_KEY = "serversense.sense.conversation";
function storedConversation(): number | undefined {
  try {
    const value = Number(window.sessionStorage.getItem(OPEN_CONVERSATION_KEY));
    return Number.isInteger(value) && value > 0 ? value : undefined;
  } catch {
    return undefined;
  }
}
function storeConversation(id: number | undefined) {
  try {
    if (id === undefined) window.sessionStorage.removeItem(OPEN_CONVERSATION_KEY);
    else window.sessionStorage.setItem(OPEN_CONVERSATION_KEY, String(id));
  } catch {
    // Storage can be unavailable; the page then simply opens without a conversation.
  }
}
function jobActivity(status: string, queuePosition?: number | null): string {
  if (status === "queued") return `Queued${queuePosition ? ` (#${queuePosition})` : ""}…`;
  if (status === "gathering_context") return "Gathering relevant telemetry…";
  if (status === "analyzing") return "SENSE AI is analyzing…";
  return "SENSE AI is responding…";
}
const terminal = new Set(["completed", "failed", "cancelled", "timed_out", "interrupted"]);

function formatElapsed(seconds: number): string {
  const whole = Math.max(0, Math.floor(seconds));
  const hours = Math.floor(whole / 3600);
  const minutes = Math.floor((whole % 3600) / 60);
  const remainder = whole % 60;
  if (hours > 0) return `${hours}h ${minutes}m ${remainder}s`;
  if (minutes > 0) return `${minutes}m ${remainder}s`;
  return `${remainder}s`;
}

export default function SensePage() {
  const { timeZone } = useTimeZone();
  const [messages, setMessages] = useState<Message[]>([]);
  const [conversation, setConversation] = useState<number>();
  const [busy, setBusy] = useState(false);
  const [draft, setDraft] = useState("");
  const [activity, setActivity] = useState("Checking server telemetry…");
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [notices, setNotices] = useState<Notice[]>([]);
  const [unread, setUnread] = useState(0);
  const [showNotices, setShowNotices] = useState(false);
  const [search, setSearch] = useState("");
  const [showHistory, setShowHistory] = useState(false);
  const [longRunningJob, setLongRunningJob] = useState<string>();
  const [activeStreamJob, setActiveStreamJob] = useState<string>();
  const [streamConversation, setStreamConversation] = useState<number>();
  const [foregroundNotify, setForegroundNotify] = useState(true);
  const [quickTelemetryError, setQuickTelemetryError] = useState("");
  const [retryingJobs, setRetryingJobs] = useState<Set<string>>(() => new Set());
  const [activeStartedAt, setActiveStartedAt] = useState<string>();
  const [clock, setClock] = useState(() => Date.now());
  const [detachedJob, setDetachedJob] = useState<string>();
  const [streamNotice, setStreamNotice] = useState("");
  const [actionError, setActionError] = useState("");
  const controllerRef = useRef<AbortController | undefined>(undefined);
  const requestIdRef = useRef<string | undefined>(undefined);
  const stoppedRef = useRef(false);
  const mountedRef = useRef(true);
  // Request sequencing: polled lists apply only responses newer than the last
  // applied one; an opened conversation applies only the newest request.
  const conversationsRequestRef = useRef({ issued: 0, applied: 0 });
  const backgroundRequestRef = useRef({ issued: 0, applied: 0 });
  const conversationRequestRef = useRef(0);
  // Non-terminal job ids seen by background polls, so a job that finishes
  // after a reload or page revisit still loads its answer into the open chat.
  const trackedJobsRef = useRef(new Set<string>());
  const firstJobsLoadRef = useRef(true);

  const reportActionError = useCallback((fallback: string) => (error: unknown) => {
    if (!mountedRef.current) return;
    setActionError(error instanceof Error && error.message ? error.message : fallback);
  }, []);

  const loadConversations = useCallback(async () => {
    const sequence = conversationsRequestRef.current;
    const request = ++sequence.issued;
    const rows = await api<Conversation[]>(
      `/api/ai/conversations${search ? `?q=${encodeURIComponent(search)}` : ""}`,
    );
    if (request <= sequence.applied) return;
    sequence.applied = request;
    setConversations(rows);
  }, [search]);
  const loadConversation = useCallback(async (id: number) => {
    const request = ++conversationRequestRef.current;
    const result = await api<{ id: number; messages: Message[] }>(`/api/ai/conversations/${id}`);
    if (request !== conversationRequestRef.current) return;
    setConversation(result.id);
    setMessages(result.messages);
  }, []);
  const loadBackgroundState = useCallback(async () => {
    const sequence = backgroundRequestRef.current;
    const request = ++sequence.issued;
    const [jobRows, notificationRows] = await Promise.all([
      api<Job[]>("/api/ai/jobs"),
      api<{ unread: number; items: Notice[] }>("/api/ai/notifications"),
    ]);
    if (request <= sequence.applied) return;
    sequence.applied = request;
    setJobs(jobRows ?? []);
    setNotices(notificationRows?.items ?? []);
    setUnread(notificationRows?.unread ?? 0);
    if (firstJobsLoadRef.current) {
      firstJobsLoadRef.current = false;
      // Arriving with no remembered conversation: open the one still being answered.
      const running = (jobRows ?? []).find((job) => !terminal.has(job.status));
      if (running && storedConversation() === undefined && !requestIdRef.current) {
        void loadConversation(running.conversation_id).catch(() => undefined);
      }
    }
  }, [loadConversation]);
  const refreshInBackground = useCallback(() => {
    void Promise.all([loadConversations(), loadBackgroundState()]).catch(() => undefined);
  }, [loadBackgroundState, loadConversations]);

  useEffect(() => {
    // A reload reopens the conversation that was on screen.
    const stored = storedConversation();
    if (stored !== undefined) {
      void loadConversation(stored).catch(() => storeConversation(undefined));
    }
  }, [loadConversation]);
  useEffect(() => {
    if (conversation !== undefined) storeConversation(conversation);
  }, [conversation]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      // Leaving the page detaches the live stream only. The durable job keeps
      // running server-side; it is never cancelled on unmount.
      controllerRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    const acknowledgeVisibleAnswers = () => {
      if (document.visibilityState !== "visible") return;
      const visibleIds = new Set(messages.map((message) => message.id));
      const seen = notices.filter((notice) =>
        !notice.read_at && notice.conversation_id === conversation &&
        notice.message_id != null && visibleIds.has(notice.message_id),
      );
      if (!seen.length) return;
      void Promise.all(seen.map((notice) =>
        api(`/api/ai/notifications/${notice.id}`, { method: "DELETE" }),
      )).then(() => {
        const ids = new Set(seen.map((notice) => notice.id));
        setNotices((current) => current.filter((notice) => !ids.has(notice.id)));
        setUnread((current) => Math.max(0, current - seen.length));
        window.dispatchEvent(new Event("serversense:notifications-updated"));
      }).catch(() => undefined);
    };
    acknowledgeVisibleAnswers();
    document.addEventListener("visibilitychange", acknowledgeVisibleAnswers);
    return () => document.removeEventListener("visibilitychange", acknowledgeVisibleAnswers);
  }, [conversation, messages, notices]);

  const viewedJob = (streamConversation === conversation ? activeStreamJob : undefined) ?? jobs.find(
    (job) => job.conversation_id === conversation && !terminal.has(job.status),
  )?.id;
  useEffect(() => {
    if (!viewedJob) return;
    const viewerId = Array.from(crypto.getRandomValues(new Uint8Array(16)),
      (byte) => byte.toString(16).padStart(2, "0")).join("");
    const path = `/api/ai/jobs/${viewedJob}/viewer`;
    // Serialize lease reports so a final clear cannot be overtaken by an
    // earlier in-flight visible report.
    let chain: Promise<void> = Promise.resolve();
    const report = (visible: boolean) => {
      chain = chain
        .then(() => api(path, {
          method: "POST",
          body: JSON.stringify({ viewer_id: viewerId, visible }),
        }))
        .then(() => undefined, () => undefined);
    };
    const update = () => report(document.visibilityState === "visible");
    // The page may be unloading, so send the clear immediately with keepalive
    // rather than waiting behind the queue; the lease also expires server-side.
    const clearOnPageHide = () => {
      void api(path, {
        method: "POST",
        body: JSON.stringify({ viewer_id: viewerId, visible: false }),
        keepalive: true,
      }).catch(() => undefined);
    };
    update();
    const timer = window.setInterval(update, 5000);
    document.addEventListener("visibilitychange", update);
    window.addEventListener("pagehide", clearOnPageHide);
    window.addEventListener("pageshow", update);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", update);
      window.removeEventListener("pagehide", clearOnPageHide);
      window.removeEventListener("pageshow", update);
      report(false);
    };
  }, [viewedJob]);

  useEffect(() => {
    void loadConversations().catch(() => undefined);
  }, [loadConversations]);
  useEffect(() => {
    void loadBackgroundState().catch(() => undefined);
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") refreshInBackground();
    }, 3000);
    const refreshVisible = () => {
      if (document.visibilityState === "visible") void loadBackgroundState().catch(() => undefined);
    };
    document.addEventListener("visibilitychange", refreshVisible);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", refreshVisible);
    };
  }, [loadBackgroundState, loadConversations, refreshInBackground]);
  useEffect(() => {
    const hasRunningJob = jobs.some(
      (job) => !terminal.has(job.status) && job.started_at != null,
    );
    if (!busy && !hasRunningJob) return;
    setClock(Date.now());
    const timer = window.setInterval(() => setClock(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [busy, jobs]);
  useEffect(() => {
    const tracked = trackedJobsRef.current;
    let reload: number | undefined;
    for (const job of jobs) {
      if (!terminal.has(job.status)) {
        tracked.add(job.id);
        continue;
      }
      if (job.id === detachedJob) {
        tracked.delete(job.id);
        setDetachedJob(undefined);
        setLongRunningJob(undefined);
        setStreamNotice("");
        if (conversation === job.conversation_id) reload = job.conversation_id;
        continue;
      }
      // While a live stream is active, its own terminal event delivers the
      // answer; defer other reloads until it settles so they cannot race it.
      if (!tracked.has(job.id) || busy) continue;
      tracked.delete(job.id);
      const noneSelected = conversation === undefined && messages.length === 0;
      if (conversation === job.conversation_id || noneSelected) reload = job.conversation_id;
    }
    if (reload !== undefined) void loadConversation(reload).catch(() => undefined);
  }, [busy, conversation, detachedJob, jobs, loadConversation, messages.length]);

  const openConversation = async (id: number) => {
    setActionError("");
    try {
      await loadConversation(id);
      setShowHistory(false);
      setShowNotices(false);
    } catch (error) {
      reportActionError("Could not open the conversation.")(error);
    }
  };
  const startNewConversation = () => {
    conversationRequestRef.current += 1;
    storeConversation(undefined);
    setConversation(undefined);
    setMessages([]);
    setShowHistory(false);
  };
  const deleteConversation = async (item: Conversation) => {
    if (!window.confirm(`Remove "${item.title}" and all of its messages?`)) return;
    setActionError("");
    try {
      await api<void>(`/api/ai/conversations/${item.id}`, { method: "DELETE" });
      if (conversation === item.id) {
        conversationRequestRef.current += 1;
        storeConversation(undefined);
        setConversation(undefined);
        setMessages([]);
      }
      await Promise.all([loadConversations(), loadBackgroundState()]);
    } catch (error) {
      reportActionError("Could not delete the conversation.")(error);
    }
  };
  const renameConversation = async (item: Conversation) => {
    const title = window.prompt("Conversation name", item.title)?.trim();
    if (!title || title === item.title) return;
    setActionError("");
    try {
      await api(`/api/ai/conversations/${item.id}`, {
        method: "PATCH",
        body: JSON.stringify({ title }),
      });
      await loadConversations();
    } catch (error) {
      reportActionError("Could not rename the conversation.")(error);
    }
  };

  const ask = async (text: string) => {
    if (!text.trim() || busy) return;
    setMessages((current) => [...current, { role: "user", content: text, source: "user" }]);
    setBusy(true);
    setDraft("");
    setActiveStartedAt(undefined);
    setStreamNotice("");
    stoppedRef.current = false;
    requestIdRef.current = undefined;
    const controller = new AbortController();
    controllerRef.current = controller;
    let streamReportedError = false;
    let receivedResult = false;
    try {
      const response = await fetch("/api/ai/chat/stream", {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json", "X-ServerSense-Request": "1" },
        body: JSON.stringify({ message: text, conversation_id: conversation }),
        signal: controller.signal,
      });
      if (!response.ok || !response.body) {
        const detail = await response.json().catch(() => ({}));
        throw new Error(detail.detail ?? `SENSE request failed (${response.status})`);
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const { done, value } = await reader.read();
        buffer += decoder.decode(value, { stream: !done });
        const blocks = buffer.split("\n\n");
        buffer = blocks.pop() ?? "";
        for (const block of blocks) {
          const event = block.match(/^event: (.+)$/m)?.[1];
          const raw = block.match(/^data: (.+)$/m)?.[1];
          if (!raw) continue;
          const data = JSON.parse(raw) as {
            message: string;
            conversation_id?: number;
            tools_used?: string[];
            model?: string;
            provider?: string;
            fallback_reason?: string | null;
            source?: "serversense" | "sense_ai";
            request_id?: string;
            job_id?: string;
            message_id?: number;
            status?: string;
            queue_position?: number;
            notify_on_completion?: boolean;
            error?: string;
            started_at?: string;
            elapsed_seconds?: number;
          };
          if (data.request_id) {
            requestIdRef.current = data.request_id;
            setActiveStreamJob(data.request_id);
            setStreamConversation(data.conversation_id);
          }
          if (data.conversation_id) setConversation(data.conversation_id);
          if (event === "activity") setActivity(data.message);
          if (event === "status") {
            if (data.started_at) setActiveStartedAt(data.started_at);
            setActivity(
              data.fallback_reason
                ? `Using fallback ${data.model}: ${data.fallback_reason}`
                : data.status === "queued"
                ? `Queued${data.queue_position ? ` (#${data.queue_position})` : ""}…`
                : data.status === "gathering_context"
                  ? "Gathering relevant telemetry…"
                  : data.status === "analyzing"
                    ? "SENSE AI is analyzing…"
                    : "SENSE AI is responding…",
            );
          }
          if (event === "delta") setDraft((current) => current + data.message);
          if (event === "reset") setDraft("");
          if (event === "backgrounded") {
            setActivity(data.message);
            if (data.job_id) setLongRunningJob(data.job_id);
            else if (requestIdRef.current) setLongRunningJob(requestIdRef.current);
            setForegroundNotify(data.notify_on_completion ?? true);
            void loadBackgroundState().catch(() => undefined);
          }
          if (event === "error") {
            streamReportedError = true;
            throw new Error(data.message);
          }
          if (event === "message") {
            receivedResult = true;
            setDetachedJob(undefined);
            setStreamNotice("");
            setLongRunningJob(undefined);
            setActiveStreamJob(undefined);
            setDraft("");
            setMessages((current) => [
              ...current,
              {
                id: data.message_id,
                role: "assistant",
                content: data.message,
                tools: data.tools_used,
                model: data.model,
                provider: data.provider,
                references: { fallback_reason: data.fallback_reason },
                source: data.source,
                elapsed_seconds: data.elapsed_seconds,
              },
            ]);
          }
          if (event === "terminal") {
            receivedResult = true;
            setDetachedJob(undefined);
            setStreamNotice("");
            setLongRunningJob(undefined);
            setActiveStreamJob(undefined);
            setDraft("");
            setMessages((current) => [
              ...current,
              {
                id: data.message_id,
                role: "assistant",
                content: data.message || data.error || `SENSE job was ${data.status}.`,
                model: data.model,
                provider: data.provider,
                references: { fallback_reason: data.fallback_reason },
                source: "sense_ai",
                elapsed_seconds: data.elapsed_seconds,
                job_id: data.message_id ? undefined : data.job_id,
              },
            ]);
          }
        }
        if (done) break;
      }
      // A clean end of stream without a result is a lost live connection, not
      // a success: follow the durable job (or report the failure) below.
      if (!receivedResult) throw new Error("The live response ended before SENSE returned a result.");
    } catch (error) {
      if (controller.signal.aborted || stoppedRef.current) return;
      setDraft("");
      const durableJobId = requestIdRef.current;
      if (durableJobId && !streamReportedError) {
        setDetachedJob(durableJobId);
        setLongRunningJob(durableJobId);
        setStreamNotice(
          "The live response connection was interrupted. The SENSE job is still running, and ServerSense will load its result when it finishes.",
        );
        void loadBackgroundState().catch(() => undefined);
      } else {
        setMessages((current) => [
          ...current,
          {
            role: "assistant",
            source: "serversense",
            content: `I couldn't complete that request: ${error instanceof Error ? error.message : "Unknown error"}`,
          },
        ]);
      }
    } finally {
      if (controllerRef.current === controller) {
        controllerRef.current = undefined;
        requestIdRef.current = undefined;
        setActiveStreamJob(undefined);
        setActiveStartedAt(undefined);
        setBusy(false);
      }
      if (mountedRef.current) refreshInBackground();
    }
  };
  const stop = () => {
    if (!busy) return;
    stoppedRef.current = true;
    setActionError("");
    const stoppedJob = requestIdRef.current;
    if (requestIdRef.current) {
      void fetch(`/api/ai/requests/${requestIdRef.current}`, {
        method: "DELETE",
        credentials: "include",
        headers: { "X-ServerSense-Request": "1" },
      })
        .then((response) => {
          if (!response.ok) throw new Error(`Could not confirm the stop request (${response.status}).`);
          if (mountedRef.current) void loadBackgroundState().catch(() => undefined);
        })
        .catch(reportActionError("Could not confirm the stop request. The job may still be running."));
    }
    controllerRef.current?.abort();
    setLongRunningJob(undefined);
    setDetachedJob(undefined);
    setStreamNotice("");
    setActiveStreamJob(undefined);
    setDraft("");
    setBusy(false);
    setMessages((current) => [
      ...current,
      { role: "assistant", source: "serversense", content: "Request stopped. The model server may take up to a minute to stop.", job_id: stoppedJob },
    ]);
  };
  const cancelJob = async (job: Job) => {
    setActionError("");
    try {
      await api(`/api/ai/requests/${job.id}`, { method: "DELETE" });
      await loadBackgroundState();
    } catch (error) {
      reportActionError("Could not cancel the analysis.")(error);
    }
  };
  const retryJob = async (job: Job) => {
    setActionError("");
    setRetryingJobs((current) => new Set(current).add(job.id));
    try {
      const retried = await api<Job>(`/api/ai/jobs/${job.id}/retry`, { method: "POST" });
      setJobs((current) => [retried, ...current.filter((item) => item.id !== retried.id)]);
      await loadBackgroundState();
    } catch (error) {
      reportActionError("Could not retry the SENSE job.")(error);
    } finally {
      setRetryingJobs((current) => {
        const updated = new Set(current);
        updated.delete(job.id);
        return updated;
      });
    }
  };
  const setJobNotification = async (jobId: string, enabled: boolean) => {
    setActionError("");
    try {
      const updated = await api<Job>(`/api/ai/jobs/${jobId}/notification`, {
        method: "PATCH",
        body: JSON.stringify({ notify_on_completion: enabled }),
      });
      setJobs((current) => current.map((job) => (job.id === jobId ? updated : job)));
      if (jobId === longRunningJob) setForegroundNotify(enabled);
    } catch (error) {
      reportActionError("Could not update the completion notification.")(error);
    }
  };
  const askQuickTelemetry = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    const question = new FormData(form).get("quick_message")?.toString().trim() ?? "";
    if (!question) return;
    setQuickTelemetryError("");
    try {
      const result = await api<{
        conversation_id: number;
        message: string;
        tools_used: string[];
      }>("/api/ai/direct", {
        method: "POST",
        body: JSON.stringify({ message: question, conversation_id: conversation }),
      });
      setConversation(result.conversation_id);
      setMessages((current) => [
        ...current,
        { role: "user", content: question, source: "user" },
        {
          role: "assistant",
          content: result.message,
          tools: result.tools_used,
          source: "serversense",
        },
      ]);
      form.reset();
      void loadConversations().catch(() => undefined);
    } catch (error) {
      setQuickTelemetryError(error instanceof Error ? error.message : "Direct telemetry failed");
    }
  };
  const openNotice = async (notice: Notice) => {
    setActionError("");
    try {
      await api(`/api/ai/notifications/${notice.id}/read`, { method: "POST" });
      if (notice.conversation_id) {
        await loadConversation(notice.conversation_id);
        setShowHistory(false);
        setShowNotices(false);
      }
      await loadBackgroundState();
    } catch (error) {
      reportActionError("Could not open the notification.")(error);
    }
  };
  const dismissNotice = async (notice: Notice) => {
    setActionError("");
    try {
      await api<void>(`/api/ai/notifications/${notice.id}`, { method: "DELETE" });
      await loadBackgroundState();
    } catch (error) {
      reportActionError("Could not dismiss the notification.")(error);
    }
  };
  const clearNotices = async () => {
    setActionError("");
    try {
      await api<void>("/api/ai/notifications", { method: "DELETE" });
      await loadBackgroundState();
    } catch (error) {
      reportActionError("Could not clear notifications.")(error);
    }
  };
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const field = new FormData(event.currentTarget).get("message")?.toString() ?? "";
    event.currentTarget.reset();
    void ask(field);
  };
  const conversationJobs = jobs.filter(
    (job) =>
      conversation !== undefined &&
      job.conversation_id === conversation &&
      !terminal.has(job.status),
  );
  // Jobs arrive newest first. A retry reuses the original user message, so only
  // its newest attempt should remain actionable.
  const newestAttemptIds = new Set<string>();
  const seenUserMessages = new Set<number>();
  for (const job of jobs) {
    if (job.user_message_id == null || !seenUserMessages.has(job.user_message_id)) {
      newestAttemptIds.add(job.id);
      if (job.user_message_id != null) seenUserMessages.add(job.user_message_id);
    }
  }
  // Earlier attempts belong to their own conversation, beside the question they answered.
  const retryableJobs = jobs.filter(
    (job) =>
      conversation !== undefined &&
      job.conversation_id === conversation &&
      newestAttemptIds.has(job.id) &&
      ["failed", "cancelled", "timed_out", "interrupted"].includes(job.status),
  );
  const shownMessageIds = new Set(messages.map((message) => message.id));
  const failureAfterMessage = new Map<number, Job>();
  const trailingFailures: Job[] = [];
  for (const job of retryableJobs) {
    if (job.user_message_id != null && shownMessageIds.has(job.user_message_id)) {
      failureAfterMessage.set(job.user_message_id, job);
    } else {
      trailingFailures.push(job);
    }
  }
  const retryableJobIds = new Set(retryableJobs.map((job) => job.id));
  // After a reload or a lost stream, the running job is drawn exactly like a live one.
  const followedJob = !busy && conversation !== undefined
    ? conversationJobs.find((job) => job.conversation_id === conversation)
    : undefined;
  const activeElapsed = activeStartedAt
    ? Math.max(0, (clock - parseTimestamp(activeStartedAt).getTime()) / 1000)
    : undefined;
  const jobElapsed = (job: Job) =>
    job.started_at
      ? Math.max(0, (clock - parseTimestamp(job.started_at).getTime()) / 1000)
      : job.inference_seconds;
  const shownDraft = busy ? draft : followedJob?.partial_response ?? "";
  const shownActivity = busy || !followedJob
    ? activity
    : jobActivity(followedJob.status, followedJob.queue_position);
  const shownElapsed = busy ? activeElapsed : followedJob ? jobElapsed(followedJob) ?? undefined : undefined;
  const panelJob = longRunningJob ?? (followedJob?.backgrounded ? followedJob.id : undefined);
  const panelNotify = panelJob === longRunningJob || !followedJob
    ? foregroundNotify
    : followedJob.notify_on_completion;
  const failureCard = (job: Job) => (
    <article className="job-card failed" key={job.id}>
      <span><Bot /></span>
      <div>
        <b>SENSE job {job.status.replaceAll("_", " ")}</b>
        <small>{job.error}</small>
        <button disabled={retryingJobs.has(job.id)} onClick={() => void retryJob(job)}><RotateCcw size={12} /> {retryingJobs.has(job.id) ? "Retrying…" : "Retry"}</button>
      </div>
    </article>
  );

  return (
    <div className="page sense-page">
      <PageHeader eyebrow="SERVER INTELLIGENCE" title="Ask SENSE">
        <button className="notice-button" onClick={() => setShowNotices((value) => !value)}>
          <Bell size={17} /> Notifications {unread > 0 && <b>{unread}</b>}
        </button>
      </PageHeader>
      {actionError && (
        <div className="form-error" role="alert">
          {actionError}{" "}
          <button type="button" className="secondary" onClick={() => setActionError("")}>Dismiss</button>
        </div>
      )}
      {showNotices && (
        <section className="sense-notifications">
          <header><b>SENSE job notifications</b><span>{notices.length > 0 && <button onClick={() => void clearNotices()}>Clear all</button>}<button aria-label="Close notifications" onClick={() => setShowNotices(false)}><X size={15} /></button></span></header>
          {notices.map((notice) => (
            <div className={`sense-notification ${notice.read_at ? "" : "unread"}`} key={notice.id}>
              <button className="notice-content" onClick={() => void openNotice(notice)}>
                <b>{notice.title}</b><small>{notice.preview}</small>
              </button>
              <button className="notice-dismiss" aria-label={`Dismiss notification: ${notice.title}`} onClick={() => void dismissNotice(notice)}><X size={14} /></button>
            </div>
          ))}
          {!notices.length && <p>No SENSE job notifications yet.</p>}
        </section>
      )}
      <div className="sense-layout">
        <aside className="conversation-list">
          <div className="conversation-list-header"><div className="conversation-heading"><span className="eyebrow">CONVERSATIONS</span></div><button className="history-toggle" aria-expanded={showHistory} onClick={() => setShowHistory((value) => !value)}><span><span className="eyebrow">CONVERSATIONS</span><small>{conversation ? conversations.find((item) => item.id === conversation)?.title : "Start or open a chat"}</small></span><ChevronDown size={16} /></button><button onClick={startNewConversation} disabled={busy}>New</button></div>
          <div className={`conversation-list-body ${showHistory ? "open" : ""}`}>
            <label className="conversation-search"><Search size={14} /><input {...nonCredentialInput} aria-label="Search conversations" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search" /></label>
            {conversations.map((item) => (
              <div className="conversation-item" key={item.id}>
                <button className={conversation === item.id ? "active" : ""} disabled={busy} onClick={() => void openConversation(item.id)}>
                  <b>{item.title}</b><small>{formatDate(item.updated_at, timeZone)}</small>
                </button>
                <button className="conversation-edit" aria-label={`Rename conversation: ${item.title}`} onClick={() => void renameConversation(item)}><Pencil size={12} /></button>
                <button className="conversation-delete" aria-label={`Delete conversation: ${item.title}`} disabled={busy} onClick={() => void deleteConversation(item)}><Trash2 size={13} /></button>
              </div>
            ))}
            {!conversations.length && <p>Your SENSE conversations will appear here.</p>}
          </div>
        </aside>
        <div className="chat-panel">
          {messages.length === 0 && conversationJobs.length === 0 ? (
            <div className="chat-welcome"><span><Sparkles /></span><h2>What would you like to understand?</h2><p>SENSE AI answers using bounded, read-only server data. Without an AI model, ServerSense answers current factual telemetry directly.</p><div className="prompt-grid">{prompts.map((prompt) => <button key={prompt} onClick={() => void ask(prompt)}>{prompt}<Send size={14} /></button>)}</div></div>
          ) : (
            <div className="messages" role="log" aria-live="polite" aria-relevant="additions" aria-label="SENSE conversation">
              {messages.map((message, index) => {
                // The saved job card carries the same notice once it has loaded.
                if (message.job_id && retryableJobIds.has(message.job_id)) return null;
                const failure = message.role === "user" && message.id != null
                  ? failureAfterMessage.get(message.id)
                  : undefined;
                return (
                <Fragment key={message.id ?? index}>
                <article className={message.role}>
                  <span>{message.role === "assistant" ? message.source === "serversense" ? <Server /> : <Bot /> : <User />}</span>
                  <div>{message.tools?.map((tool) => <small className="tool" key={tool}>Checked {tool.replace("get_", "").replaceAll("_", " ")}</small>)}{message.references?.fallback_reason && <small className="model">Fallback used: {message.references.fallback_reason}</small>}<ReactMarkdown>{message.content}</ReactMarkdown>{message.role === "assistant" && <small className={`model ${message.source ?? "sense_ai"}`}>{message.source === "serversense" ? "ServerSense · live telemetry" : `SENSE AI · ${message.model ?? "configured model"}${message.elapsed_seconds != null ? ` · Elapsed ${formatElapsed(message.elapsed_seconds)}` : ""}`}</small>}</div>
                </article>
                {failure && failureCard(failure)}
                </Fragment>
                );
              })}
              {(busy || followedJob) && (
                // Streaming tokens are not announced one by one; the finished answer is.
                <article className="assistant" aria-live="off" aria-busy="true">
                  <span><Bot /></span>
                  {shownDraft ? (
                    <div>
                      <ReactMarkdown>{shownDraft}</ReactMarkdown>
                      <small className="streaming-label">SENSE AI · Streaming{shownElapsed != null ? ` · Elapsed ${formatElapsed(shownElapsed)}` : ""}</small>
                    </div>
                  ) : (
                    <div><div className="thinking"><i /><i /><i /> {shownActivity}</div>{shownElapsed != null && <small className="model">Elapsed {formatElapsed(shownElapsed)}</small>}</div>
                  )}
                </article>
              )}
              {panelJob && (
                <section className="long-running-panel" aria-live="polite">
                  <div className="long-running-status">
                    <div>
                      <b>SENSE AI is still working.</b>
                      <p>{streamNotice || "You can stay here and continue watching, or leave this page and return later."}</p>
                    </div>
                    <label>
                      <input {...nonCredentialInput}
                        type="checkbox"
                        checked={panelNotify}
                        onChange={(event) => void setJobNotification(panelJob, event.target.checked)}
                      />
                      Notify me when complete
                    </label>
                  </div>
                  <form {...nonCredentialInput} className="quick-telemetry" onSubmit={(event) => void askQuickTelemetry(event)}>
                    <input {...nonCredentialInput} name="quick_message" aria-label="Ask a current telemetry question" placeholder="Ask a current telemetry question while SENSE AI works…" />
                    <button>Ask ServerSense</button>
                  </form>
                  {quickTelemetryError && <small className="quick-telemetry-error">{quickTelemetryError}</small>}
                </section>
              )}
              {conversationJobs.filter((job) => job.id !== activeStreamJob && job.id !== longRunningJob && job.id !== followedJob?.id).map((job) => (
                <article className="job-card" key={job.id}>
                  <span><Clock3 /></span>
                  <div>
                    <b>SENSE AI · {job.status.replaceAll("_", " ")}</b>
                    <small>
                      {job.active_model ?? job.model}
                      {job.queue_position ? ` · queue #${job.queue_position}` : ""}
                      {job.queue_wait_seconds != null ? ` · waited ${Math.floor(job.queue_wait_seconds)}s` : ""}
                      {job.time_to_first_token_seconds != null ? ` · first token ${job.time_to_first_token_seconds.toFixed(1)}s` : ""}
                      {jobElapsed(job) != null ? ` · Elapsed ${formatElapsed(jobElapsed(job)!)}` : ""}
                      {job.generated_tokens != null ? ` · ~${job.generated_tokens} tokens` : ""}
                    </small>
                    {job.fallback_reason && <small>Fallback used: {job.fallback_reason}</small>}
                    {job.partial_response && <ReactMarkdown>{job.partial_response}</ReactMarkdown>}
                    {job.backgrounded && (
                      <label className="job-notify-toggle">
                        <input {...nonCredentialInput}
                          type="checkbox"
                          checked={job.notify_on_completion}
                          onChange={(event) => void setJobNotification(job.id, event.target.checked)}
                        />
                        Notify me when complete
                      </label>
                    )}
                    <div><button onClick={() => void cancelJob(job)}><Square size={12} /> Cancel analysis</button></div>
                  </div>
                </article>
              ))}
              {trailingFailures.slice(0, 3).map(failureCard)}
            </div>
          )}
          <form {...nonCredentialInput} className="chat-input" onSubmit={submit}><input {...nonCredentialInput} name="message" aria-label="Ask SENSE" placeholder="Ask about telemetry or request deeper analysis…" disabled={busy || followedJob !== undefined} />{busy ? <button type="button" className="stop" aria-label="Stop response" onClick={stop}><Square /></button> : followedJob ? <button type="button" className="stop" aria-label="Stop response" onClick={() => void cancelJob(followedJob)}><Square /></button> : <button aria-label="Send"><Send /></button>}</form>
        </div>
      </div>
    </div>
  );
}
