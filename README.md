# ServerSense

ServerSense is a private, self-hosted monitoring and storage-intelligence application designed for Unraid. It combines deterministic capacity forecasts, array and pool visibility, disk/SMART and Docker monitoring, measured network transfer rates, rule-based alerts, and **SENSE**, a read-only assistant powered by your choice of local or OpenAI-compatible model.

> Current status: ServerSense v1.0.0. See [docs/COMPLETION_AUDIT.md](docs/COMPLETION_AUDIT.md) for verified completion evidence and known limitations.

## Quick start with Docker Compose

Requirements: Docker Engine with Compose v2 and an x86-64 Linux or Unraid host.

```bash
cp .env.example .env
# Replace SERVERSENSE_SECRET_KEY with: openssl rand -hex 32
docker compose up --build -d
```

Open `http://YOUR-SERVER-IP:8080`, create the local administrator, and follow first-launch setup. Data, encrypted provider credentials, logs, backups, and the SQLite database live under `./config`, mounted as `/config` in the container.

Container output omits successful HTTP access entries, including UI polling and health checks, to keep routine logs quiet. Failed HTTP requests and application warnings/errors remain visible; `SERVERSENSE_LOG_LEVEL` controls application log verbosity. The persistent `/config/logs/serversense.log` rotates at 5 MB and retains five backups, bounding the active log set to approximately 30 MB. Identical SMART-unavailable warnings are emitted once and then at most once every six hours per device; a changed failure is logged immediately, and a successful read resets suppression.

Set the standard container `TZ` variable to an IANA timezone such as `America/Chicago`. It is the authoritative timezone for all displayed dates, chart labels, SENSE relative-date interpretation, and overview update times. When `TZ` is absent, a validated timezone fallback can be saved under **Settings → General**; UTC is used until one is selected.

Live monitoring is the first-launch default. For a demo on non-Unraid hardware, explicitly select demo data during setup or set `SERVERSENSE_DEMO_MODE=true`. Demo telemetry is labeled and is never mixed into live collection.

Network rates are calculated from consecutive persisted byte counters, so a new live installation shows **Learning** until two valid samples exist. Counter resets are treated as unavailable data rather than traffic spikes. Unraid pool capacity is normalized from the read-only WebGUI metadata mount and appears on the Storage page and in SENSE's read-only pool tool.

After live setup, ServerSense polls for the first collector run and the Disks page reports that telemetry is being collected instead of showing a misleading zero-device total. Empty Unraid disk slots are ignored. When direct `smartctl` access is unavailable, ServerSense uses Unraid's normalized temperature and device-status metadata as a conservative fallback; unavailable values remain explicitly unknown. Manufacturer names are accepted only from a conservative known-vendor mapping rather than guessed from arbitrary model or serial text. The Unraid template grants read-only SATA/SAS and NVMe block-device access through narrow Docker device cgroup rules plus the `SYS_RAWIO` capability needed for SAT passthrough, without privileged mode.

Combined array capacity is calculated from the assigned Unraid data-disk filesystem totals in read-only runtime metadata. Parity, boot, individual-device totals, and named pools such as cache are excluded; pools are reported separately. ServerSense never falls back to the container root filesystem when capacity metadata is unavailable. Forecasts, history, alerts, dashboards, and SENSE use only samples from the newest compatible measurement source, so older `/mnt/user` or fallback samples cannot be mixed into normalized array trends. Signed dashboard trend rates use human-readable decimal units, such as `-846.7 GB/day`, instead of raw bytes. The 24-hour storage chart shows measured history only; future projections appear only on longer-range views. The 24-hour storage chart labels its horizontal axis with configured-timezone 12-hour times; longer ranges use dates, and hover labels include the full local date, 12-hour time, and timezone.

Live CPU, memory, and network telemetry is collected every 30 seconds by default, then temporarily every 5 seconds while an authenticated ServerSense UI is visible. The visible UI renews a process-local 45-second activity lease; hidden or closed tabs stop renewing it and collection automatically returns to the background cadence. Docker is collected every 15 seconds while active and every 30 seconds otherwise. Container state-change timestamps are carried forward during collection, keeping Overview and Docker reads independent of retained Docker-history size. While visible, Overview and Alerts refresh every 5 seconds, Docker every 15 seconds, and Storage, Disks, and disk details every 60 seconds; every monitoring page also refreshes immediately when the browser tab becomes visible again. SMART inventory remains independent at a conservative 15-minute cadence to avoid excessive hardware polling; storage history remains hourly. These intervals can be overridden with the corresponding `SERVERSENSE_*_INTERVAL_SECONDS` environment variables shown in `.env.example`.

Authenticated API responses are explicitly non-cacheable. Overview displays the freshest page telemetry time; Storage, Disks, disk details, and Docker display their source sample times; and each deterministic or cached SENSE insight displays its own measurement or generation time in the configured timezone. The global status says monitoring is active instead of implying that every slow-cadence measurement changes continuously. This makes stale cached summaries, older alert explanations, unchanged measurements, and stalled collectors distinguishable from current telemetry.

User-facing UI and SENSE summary times use a 12-hour clock with AM/PM in the configured timezone.

Deterministic 7/30/90-day forecasts estimate net growth between substantial cleanup steps instead of comparing usage across those deletions. A cleanup step must exceed both 0.5% of capacity and eight times the median absolute sample change; immediate rebounds are treated as transient readings. Ordinary smaller deletions and sustained declines remain part of the net trend. Days remaining always uses the latest measured free space, and storage charts retain the actual deletion drops. This estimates continued consumption without assuming future bulk cleanups will recur.

## Published Docker image

Every push builds and publishes an x86-64 image to GitHub Container Registry. Pull the latest default-branch build with:

```bash
docker pull ghcr.io/jjermany/serversense:latest
```

Branch pushes also receive a branch tag and an immutable `sha-<commit>` tag. Version tags such as `v1.1.0` additionally publish `1.1.0` and `1.1`. The package must be made public in the repository's GitHub package settings before unauthenticated hosts can pull it.

Docker layer caching uses GitHub Actions cache v2 with a dedicated ServerSense scope. Cache-upload failures are non-blocking; application verification, image build, and registry push failures still fail the workflow. A missing cache results in a fresh build.

## Unraid installation

Use `ghcr.io/jjermany/serversense:latest`, build on a Docker-capable machine, or use Compose directly. The intended container configuration is documented in [docs/UNRAID.md](docs/UNRAID.md); an importable template draft is at [unraid/serversense.xml](unraid/serversense.xml).

Required mounts:

| Container path         | Host path                       | Mode       | Purpose              |
| ---------------------- | ------------------------------- | ---------- | -------------------- |
| `/config`              | `/mnt/user/appdata/serversense` | read/write | All persistent state |
| `/var/local/emhttp`    | `/var/local/emhttp`             | read-only  | Unraid disk metadata |
| `/etc/unraid-version`  | `/etc/unraid-version`           | read-only  | Platform detection   |
| `/dev`                 | `/dev`                          | read-only  | SMART device queries |
| `/var/run/docker.sock` | `/var/run/docker.sock`          | read-only  | Docker inventory     |

The Docker API is powerful even through a read-only bind. ServerSense uses it only in a restricted collector and never exposes it to SENSE. Do not publish ServerSense directly to the public internet; put it behind a trusted TLS reverse proxy if remote access is required.

## SENSE model setup

Monitoring works when AI is disabled. In **Settings → SENSE AI**, select:

- **Built-in deterministic mode** for safe answers assembled directly from telemetry.
- **Ollama-compatible** for a local Ollama endpoint (native `/api/chat`, with automatic fallback to the OpenAI-compatible `/v1` API for servers that only implement it).
- **OpenAI-compatible API** for another compatible local or remote provider.

ServerSense routes clear current-fact questions—such as combined-array free space, disk temperature, container state, CPU/memory, uptime, parity state, and named-pool capacity—to deterministic read-only services without calling a model. These responses are labeled **ServerSense · live telemetry**. Explanation, diagnosis, historical synthesis, recommendations, and general conversation are labeled **SENSE AI** and use the model selected when the request is submitted. The sidebar reports the configured AI provider and model when enabled, or clearly states that no AI model is configured. Interactive Ollama analysis uses low reasoning, then automatically retries once without a separate reasoning trace if the model produces no visible content. Ollama versions that accept graded reasoning levels only for some model families (for example rejecting `low` for Qwen models with HTTP 400) are retried without a separate reasoning level for the rest of that job. When a model endpoint returns an HTTP error, the job error includes the provider's short error reason (bounded to 200 characters with control characters removed). A provider completion that remains empty is recorded as a failed job rather than a successful empty message.

Configure the endpoint without `/v1`, discover or enter a model name (after **Refresh**, detected models from the saved endpoint appear in a dropdown with a manual-entry option), an optional API key, the model's reasoning preference, retention, and notification defaults. Everything else is managed by ServerSense: there are no context-window, response-token, temperature, timeout, tool-call, queue, background-threshold, or runtime settings to tune. ServerSense applies fixed safe bounds on every read (previously saved tuning values from older versions are ignored): a 300-second hard maximum runtime, a 120-second provider inactivity timeout with a 10-second connection limit, six shared tool calls per job, a 1,024-token visible-answer reserve (plus extra reasoning room for thinking models, never more than a quarter of the model's context), a 30-second background threshold, one concurrent job with a 10-job queue, and 30,000/20,000-character prompt/telemetry secondary caps. A previously saved API key can be explicitly cleared without changing the remaining AI configuration.

**Automatic context sizing.** Each job, and each connection test, detects the selected model's context independently for the primary and fallback models, outside any database transaction, with short timeouts, bounded responses, no redirects, and a small 60-second cache:

- **Ollama** is called through its native `/api/chat` API so ServerSense can size `num_ctx` per request — users never need `OLLAMA_CONTEXT_LENGTH`. ServerSense estimates the prompt, tool schemas and output reserve conservatively (three characters per token) and requests the smallest of 8,192, 16,384 or 32,768 tokens that fits, never above the model's trained maximum (`/api/show` `<arch>.context_length`) and capped at 32,768 to keep memory use sane. When `/api/ps` shows the model already loaded with a large-enough context, that exact size is reused to avoid reloading the model; within one job the size never shrinks between tool turns. If Ollama still reports a context overflow, ServerSense re-checks the loaded context and retries once (larger, smaller, or without tool schemas) before failing with an application-authored message. Servers labeled Ollama-compatible that implement only `/v1` are detected (a 404/405 from `/api/chat`, or missing `/api` routes) and remembered briefly; they use `/v1/chat/completions` with the detected loaded/Modelfile context, or a conservative 4,096 tokens, and a context failure explains how to raise `OLLAMA_CONTEXT_LENGTH` or Modelfile `num_ctx`.
- **OpenAI-compatible** endpoints use context metadata from `/v1/models` when present (`context_length`, `max_context_length`, `max_model_len`, …), otherwise 8,192 tokens. A provider context-length rejection retries once at half the budget (minimum 4,096) and then fails safely.
- **Codex** context is provider-managed.

The detected context bounds one total prompt budget after reserving response tokens and request/tool-schema overhead; the character caps remain secondary safety limits, and the budget is re-enforced after every tool result. When native tool schemas do not leave room for results, that request runs in curated-context mode (pre-gathered telemetry, no tools) instead of failing. Context errors never trigger model fallback.

**Reasoning.** One **Reasoning** choice per model (`default`, `off`, `on`, `low`, `medium`, `high`) is offered according to the model's detected capabilities: Ollama models without the `thinking` capability have no control; thinking models toggle Off/On (default On); gpt-oss models offer Low/Medium/High (default Low); Codex offers Low/Medium (default)/High; OpenAI-compatible models offer Default/Low/Medium/High, where Default sends no reasoning field. A stored value the model does not support falls back to the model default, Ollama retries once without the reasoning field if it rejects the value, and an empty thinking answer is retried once with reasoning off. Background explanations and dashboard summaries keep reasoning off (Codex: low).

The background threshold only changes the UI state; the managed maximum runtime is the hard overall execution limit for interactive inference and cached dashboard-summary generation. The provider inactivity timeout limits how long an interactive request may wait between response data, and connection setup remains narrowly bounded, so either can stop a stalled request before the overall maximum runtime. Job errors identify which limit fired and show both relevant values. The connection test verifies model discovery and a minimal generation and reports the detected context (for example `Connected to qwen3.5:4b · context sized automatically up to 32,768 tokens`). `GET /api/settings/ai/model-info?target=primary|fallback&model=…` reports a model's reasoning options, default, context length/source, and tool support for the saved connection. Native read-only tool calls are used when they fit, with an automatic retry using bounded pre-gathered telemetry when a compatible provider rejects tool fields. API keys are encrypted at rest using a key derived from `SERVERSENSE_SECRET_KEY` and are never copied into a job snapshot.

AI requests are persistent jobs with a default concurrency of one and a bounded FIFO queue. They expose queued, context-gathering, analyzing, streaming, completed, failed, cancelled, timed-out, and interrupted states, plus queue wait, first-token, and inference timing. Active SENSE messages show a live elapsed inference time, interpreting offset-free persisted timestamps as UTC, and completed AI messages retain their final elapsed time after reload. After 30 seconds by default, the UI explains that the request is still running and keeps streaming; navigating away, reloading, or disconnecting the stream does not cancel it. If the live browser stream is interrupted, the UI follows the durable job through polling and loads its eventual result instead of presenting the transport failure as a ServerSense answer. Direct ServerSense telemetry remains available from the long-running panel. A restart marks an in-flight provider stream interrupted rather than silently replaying it; queued work remains queued, and retries are explicit. Once a retry is accepted, its new attempt replaces the older failed attempt as the actionable job so the stale Retry control is not shown beside an active replacement. Retries obey the same queue limit as new requests, and an attempt that has already been retried cannot be retried again. A queued job uses the current saved API key only while the provider and endpoint still match those captured when it was queued (checked separately for the primary and fallback models); otherwise the job fails with a message asking you to retry with the current settings, and the key is never sent to the earlier endpoint. Broad “what changed” requests use one bounded pre-gathered snapshot of storage history, alerts, media activity, current container state-change timestamps, and overview telemetry. The snapshot supplies one canonical measured storage delta, separates confirmed paired quality upgrades from unmatched upgrade deletions, and does not treat a state-change timestamp alone as proof of a container restart. Long-running completion notifications are deduplicated, linked to the conversation, dismissible individually or as a group, and controlled globally and per job. Eligible job results are also delivered through enabled webhook, Discord, Pushover, and email providers when the SENSE job notification category is enabled. Notification bodies contain a plain-text summary of the result capped at 200 characters, allowing the result to be checked without opening ServerSense. Cancellation, timeout, interruption, and provider failure preserve any generated text as a clearly labeled partial assistant entry. SENSE enforces one total prompt budget across instructions, normalized telemetry, summary, references, and recent active messages. Conversations can be searched, renamed, deleted, and retained for the configured number of days (30 by default).

The dashboard shows why a model summary is unavailable, including disabled configuration, missing telemetry, interactive-job priority, generation in progress, and safe failure/retry information. Use **Refresh** in the SENSE insight card to request a new summary immediately, bypassing the schedule and failure cooldown. Requests are authenticated, deduplicated, and persisted for the isolated background worker; refreshing does not enable AI or summaries and still yields to interactive SENSE work. The current valid cached summary and deterministic insights stay visible during refresh.

Codex background summaries send their normalized facts once, using compact JSON and at most ten confirmed-upgrade title examples with truncation labeled; measured counts remain intact. Both the managed token budget and the managed character cap still apply. New failures distinguish context/response limits, authentication, provider-confirmed subscription exhaustion, temporary rate limiting, empty responses, protocol errors, and connection failures, with safe recovery guidance on the dashboard. Older generic `provider_error` records cannot be retrospectively diagnosed; a new refresh records the more specific category when available.

Optional cached dashboard summaries yield to queued or active interactive SENSE jobs. Provider, timeout, malformed-response, and presentation-policy failures are recorded only as safe internal categories and use a persistent exponential retry cooldown from 15 minutes up to 6 hours, preventing a failing local model from being invoked every five minutes. A successful summary resets the failure streak, and changing the configured provider or model permits an immediate fresh attempt.

For AI-assisted media explanations, add one or more named **Sonarr** or **Radarr** instances in **Settings → Integrations**. Names are fully configurable, so separate instances such as `Movies` and `Anime` remain distinguishable in summaries and follow-up lists. ServerSense encrypts each API key, polls only fixed read-only v3 status, history, calendar, and media-inventory endpoints while AI is enabled, and stores bounded normalized activity rather than raw responses or filesystem paths. Quality upgrades are confirmed only from the provider's explicit `Upgrade` deletion reason; a grab, import, rename, or quality difference alone is never upgrade evidence. For both Sonarr and Radarr, ServerSense correlates persisted history by integration and stable provider media identity, using a bounded grab → `Upgrade` deletion → import sequence when the grab is available and retaining nearby `Upgrade` deletion/import pairing when it is not. Pairing is chronological and one-to-one: each `Upgrade` deletion pairs with one following import within ten minutes and before the item's next `Upgrade` deletion, preferring an import corroborated by an earlier matching grab and otherwise the nearest following import, so a later plain re-import cannot displace the actual replacement. Correlation runs before reporting-period and event filters, so a replacement remains classified across polling cycles and in import-only title lists. General activity lists expose the replacement as one `quality_upgraded` event rather than an unclassified import plus a deletion. When both provider-reported sizes are present, SENSE can report the old size, replacement size, and logical net change (`replacement - old`) for one upgrade or a bounded set; missing sizes are never estimated, and this calculation remains distinct from measured array growth. Upcoming Sonarr entries use the episode `airDateUtc`; upcoming Radarr entries prefer Radarr's provider-selected calendar `releaseDate` and retain its matching theatrical, digital, or physical event type. These entries may be grabbed when eligible—they are not guaranteed scheduled downloads. SENSE receives explicit configured-timezone, 12-hour display values alongside internal UTC timestamps and must use only the local form in user-facing answers. Import totals are gross event evidence and remain separate from measured net array change; correlation does not prove the media activity caused that change.

**Media inventory evidence:** While AI context collection is enabled, ServerSense collects an inventory for each enabled Sonarr/Radarr integration on the first eligible poll and then hourly. Settings → Integrations shows the last complete snapshot, file count, and collection failure status; failures retry on the hourly cadence. The first complete collection establishes a baseline. Subsequent snapshots record files added, removed from the provider inventory, replaced, or changed in reported size, preserving old/new titles, stable identities, qualities and sizes without storing paths. Multi-episode files count once. The latest complete inventory survives restarts and failed collections; the change ledger follows the configured telemetry retention. A source URL change starts a fresh baseline and discards that integration's stored history and calendar entries so records from two servers never mix; deleting an integration removes its inventory and ledger.

SENSE uses the read-only get_media_inventory_changes tool for storage-change and deleted-media questions and includes this evidence in broad change snapshots. Counts and known logical byte totals are calculated separately from the bounded title list (up to 100 changes). Unknown sizes stay unknown; intervals crossing the requested start are labeled and excluded from period totals. Matching Upgrade deletion/import history is required to confirm an upgrade. Inventory disappearance does not prove physical disk deletion, and logical sizes cannot be reconciled with array usage without verified storage scope and hardlink/overlap information. Changes entirely between polls may be missed. Collection is bounded to 50,000 files, 2,000 series, 200,000 scanned records, 16 MiB of normalized inventory and a 120-second scan budget (with bounded in-flight HTTP requests); partial, malformed or over-limit collections preserve the previous snapshot. No PDF reports or scheduled report delivery are included in this stage.

**Add a cached AI dashboard summary** is a separate opt-in for the existing SENSE Insight card. It adds one short model-generated overview above the unchanged deterministic storage and temperature insights. The isolated background worker starts 30 seconds after ServerSense and checks every five minutes, so the first attempt after enabling normally occurs within five minutes. It releases its database read transaction before contacting the model, and SQLite uses WAL mode so a slow model cannot block monitoring commits or Overview readers. It requires a configured provider, model, valid endpoint, and at least one current storage sample. One day of history does not block a summary: the deterministic forecast remains in its learning state until it has at least three samples spanning two days, and the model summary must describe that uncertainty. Generation runs outside telemetry collection and dashboard requests, uses ServerSense's managed maximum runtime and response-token bounds, refreshes no more than every six hours (or after a meaningful alert/media change with a 15-minute minimum interval), and uses bounded normalized facts with no tools. Ollama summary requests use the native chat API with a request-sized context and disable a separate reasoning trace so thinking-capable models reserve their output budget for the short final answer. Local calendar times are supplied in 12-hour AM/PM form, and unambiguous bare 24-hour clock values in model output are converted deterministically before validation. ISO timestamps and malformed clock values are not rewritten. Calendar entries must remain upcoming/eligible rather than guaranteed imports or downloads, and exhaustion-risk claims require a deterministic forecast. Summaries that still violate those rules are discarded with a safe categorical reason such as `24_hour_time`, `guaranteed_media`, or `unsupported_storage_reassurance`; generated text is never logged. A measurement-source change invalidates an older summary immediately. A successful summary is cached; model errors leave the existing card untouched, and summaries older than 12 hours are hidden.

**Explain new alerts with SENSE** is an explicit opt-in. When enabled, each newly detected deterministic alert batch is sent to the configured model once for a concise explanation. These background requests expose no tools, their output is stored with model provenance, and collection/alert delivery continues if the provider is unavailable.

Stopped containers must remain continuously non-running for at least 10 minutes before ServerSense creates an alert, avoiding transient stops during appdata backups and updates. Alerts are deduplicated while active and resolve automatically when a later measurement shows the condition has cleared: storage and forecast alerts from the current storage source, SMART and temperature alerts from the newest disk snapshot (a missing temperature reading never resolves a hot-disk alert), and stopped-container alerts from a running sample. Missing telemetry never resolves an alert, and a capacity reading of zero never produces a low-space alert. A recurrence after resolution creates a new alert and notification, even if the earlier alert was dismissed. New alerts are delivered to notification providers before any optional SENSE explanation is requested. Alert acknowledgements are persisted and shown in the alert history, while dismissed alerts are retained in storage but hidden from the alert history, dashboard, and SENSE context. The alert API lists the newest 200 non-dismissed alerts with their UTC `resolved_at` time, can acknowledge every active, unacknowledged, non-dismissed alert at once (`POST /api/alerts/acknowledge-all`, returning the count), and can undo a dismissal (`POST /api/alerts/{id}/restore`). The Alerts page filters by status (all, active, resolved) and severity, offers **Acknowledge all** when two or more alerts are open, shows an eight-second **Undo** after dismissing, and displays when an alert resolved. If a live page refresh fails after data has loaded, the page keeps the last data and shows when it was last updated with a Retry action, so a failing poll never looks current. Alert settings configure free-space percentage, projected exhaustion lead time in days, and disk temperature. Delivery categories can independently include or exclude low space, forecast, SMART, temperature, stopped-container alerts, and long-running SENSE job results while still recording every monitoring alert in ServerSense. Each selected new alert or eligible SENSE result is dispatched to every enabled notification provider; the per-provider test controls in Settings can verify live credentials and connectivity.

Alert checks and SENSE inventory tools load only the newest disk/container snapshot. Stopped-container checks query one status at the 10-minute boundary and any subsequent running evidence rather than loading retained Docker history into memory. An Alembic migration adds a container/timestamp index so these evidence queries avoid sorting a container's full retained history. Removed devices do not generate current alerts, and Docker clients are closed even when collection fails. These checks keep application memory independent of retained inventory-history size. The SQLite database and logs remain under `/config` (the Unraid appdata mapping); placing appdata on cache does not prevent memory pressure from application queries. Older versions loaded the full Docker and disk histories repeatedly, so rebuilding/updating the image is required to receive this fix.

Settings opens to General and presents one purpose-focused section at a time: General, Security, SENSE AI, Alerts, Notifications, Integrations, and Maintenance. Navigation supports direct links and browser history, keeps unsaved form values while switching sections, and includes a retryable error state when configuration cannot be loaded. SENSE AI includes quick links to connection, fallback, response, resource-limit, and automation controls. General reports the live or demo mode chosen during first-launch setup; that mode remains locked to prevent demo and live telemetry from sharing a database. Notifications configures and individually tests generic webhooks, Discord webhooks, Pushover, and SMTP email; Integrations manages separately named Sonarr/Radarr instances. Save and test controls show in-progress state and nearby success or error feedback. Credentials are encrypted at rest. Alert delivery does not require AI; media history collection is AI-only.

SENSE can call only the read-only functions in `services/tools.py`. It has no shell, file, Docker-control, or Unraid mutation tool.

Select **Codex (ChatGPT subscription)** under **Settings → SENSE AI** to use a ChatGPT plan. Choose **Sign in with ChatGPT**, open the official device-login link, and enter the one-time code. Device-code authentication must be enabled in your ChatGPT security settings or workspace permissions. Select Codex to automatically load its model picker, choose a model, save settings, then test the connection; the catalog alone does not confirm account entitlement. A context window of at least 32768 is recommended for SENSE's tool schema and telemetry. The Docker image packages Codex CLI 0.161.0; local development needs a Codex executable on PATH, or an explicit `SERVERSENSE_CODEX_BINARY` installation path.

Codex manages credential renewal in a private `/config/codex` directory. Its `auth.json` contains sensitive OAuth credentials protected by directory/file permissions; it is not a ServerSense API key and is excluded from Settings exports and diagnostic bundles. Preserve the `/config` mount across upgrades. Sign out in Settings to remove Codex authentication, after queued or active Codex jobs finish or are cancelled. Use this device-login integration for a local, self-hosted installation; OpenAI's [app-server authentication documentation](https://learn.chatgpt.com/docs/app-server) directs commercial and hosted services to the separately registered Sign in with ChatGPT flow.

Codex responses use the existing durable SENSE jobs, streaming UI, cancellation, history, and retention. Each model turn receives bounded conversation context in an ephemeral, environment-free Codex session; ServerSense validates and executes only its existing read-only tools between turns. No shell, arbitrary log/file reading, approvals for server changes, or Docker/Unraid controls are added. Temperature is managed by Codex. The response-token setting reserves prompt space and conservatively caps visible output at three characters per configured token; Codex's app-server does not expose a per-turn output-token limit. Overall runtime, inactivity, stream bytes/events, text, and tool arguments are separately bounded.

Settings shows provider-reported allowance windows, usage percentages, and reset times in the configured timezone, with the usage measurement timestamp and a refresh control. A subscription-exhaustion failure explains the reported future reset times; absent reset information is explicitly unknown, and a generic HTTP 429 is treated as temporary rate limiting rather than proof of exhausted subscription allowance. Other Codex clients, optional dashboard summaries, and proactive alert explanations can consume the same plan allowance. No automatic credit purchase is performed.

Configure an optional **Fallback model** under **Settings > SENSE AI**. For Codex with a local backup, select Ollama-compatible as the fallback provider and enter your existing Ollama endpoint/model; its context is detected automatically. Codex also has an automatically loaded model picker when used as fallback. The fallback has its own reasoning choice, independently detected context and capabilities, and encrypted API credentials; blank credentials preserve the saved key, and the separate clear action removes it. Save before testing either connection. Subscription exhaustion, authentication/access failures, temporary rate limiting, connection/inactivity failures, and unavailable endpoints can trigger one fallback attempt. Tool compatibility retries occur first in Auto mode. Both providers share the job's response/tool limits and overall maximum runtime; cancellation, invalid tool requests, context/stream/output limit violations, and the overall timeout do not trigger failover. Each new request tries the primary again, so Codex is used again once allowance returns. Jobs snapshot both configurations without credentials, record the answering provider/model and safe primary failure notice, and preserve failed partial output as an incomplete history entry. Optional background explanations and summaries use the same single fallback policy without tools.


## Local development

Backend (PowerShell):

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes -r backend/requirements-dev.lock
.\.venv\Scripts\python.exe -m pip install --no-deps -e backend
$env:SERVERSENSE_CONFIG_DIR="./config"
$env:SERVERSENSE_SECRET_KEY="development-secret-change-this"
.\.venv\Scripts\python.exe -m uvicorn serversense.main:app --reload
```

Backend dependencies are locked with hashes: `backend/requirements.lock` (runtime, used by the Docker image) and `backend/requirements-dev.lock` (runtime plus test and lint tools, used by CI and local development). Both are universal locks for Python 3.12 generated from `backend/pyproject.toml`. After changing dependencies in `pyproject.toml`, or to take newer releases, regenerate both and run the full verification:

```powershell
.\.venv\Scripts\python.exe -m pip install uv
cd backend
..\.venv\Scripts\python.exe -m uv pip compile pyproject.toml --universal --python-version 3.12 --generate-hashes --no-header -o requirements.lock --upgrade
..\.venv\Scripts\python.exe -m uv pip compile pyproject.toml --extra dev --universal --python-version 3.12 --generate-hashes --no-header -o requirements-dev.lock --upgrade
cd ..
```

The weekly **Dependency canary** workflow tests the newest versions `pyproject.toml` allows without publishing anything, so an upstream release that breaks the build shows up there before the locks are refreshed.

Frontend:

```powershell
cd frontend
npm.cmd install
npm.cmd run dev
```

Verification:

```powershell
.\.venv\Scripts\python.exe -m pytest backend/tests -q
.\.venv\Scripts\python.exe -m ruff check backend
.\.venv\Scripts\python.exe -m ruff format --check backend
.\.venv\Scripts\python.exe -m mypy backend/src
cd frontend
npm.cmd test
npm.cmd run lint
npm.cmd run build
npm.cmd run test:e2e:install  # first run only
npm.cmd run test:e2e
cd ..
docker compose build
```

The end-to-end command builds the production image, starts it with an isolated temporary `/config`, verifies setup and the primary application flows in Chromium, and removes the test container afterward.

OpenAPI documentation is available at `/docs` in development and production.

API mutations require `X-ServerSense-Request: 1`; the bundled browser client supplies it automatically. External scripts must include it on POST, PUT, PATCH, and DELETE requests. The development client uses Vite's same-origin API proxy; cross-origin CORS access is disabled. Request bodies are limited to 128 KiB and must arrive within 15 seconds. Login attempts are limited independently by account and source address, with bounded, expiring limiter storage. First-run account creation is serialized so concurrent setup requests cannot create multiple administrators. Validation errors omit submitted values, and HTTP client URL/protocol logs and SQL parameter values are suppressed to protect webhook tokens. Set a stable random `SERVERSENSE_SECRET_KEY`; startup no longer falls back to a shared development key.

Forecast slope calculations use at most 256 evenly spaced samples from each selected window (including both endpoints), preserving the full sample count and coverage for confidence. This bounds each calculation to 32,640 slopes and caches recent inputs. Dense-window results are an approximation of the full pairwise median; sparse windows retain the original calculation. Forecast queries load only the latest relevant 30/90-day history, and Overview polling reuses a small forecast cache keyed by the measurement source, newest sample and window sample count, so the 90-day window is reloaded only when new storage data arrives; exhaustion dates are still re-anchored to the current time. Storage chart history returns at most 1,000 points for any range: larger windows are divided into equal time buckets in SQL and keep the latest measured sample of each bucket, always including the newest sample in chronological order. The SENSE storage-history tool reads only the latest 500 samples in SQL while reporting the full-window sample count, first sample, and truncation. SENSE media history examines at most the newest 5,000 records per request (including correlation precursors loaded before period filters); when that bound is reached, event counts, gross import bytes, and explicit Upgrade deletions are computed exactly in SQL and the result labels paired-upgrade evidence as truncated. Disk temperature charts show the latest 500 measurements in chronological order. Synchronous external responses are limited to 8 MiB and redirects are rejected. Gzip/deflate decoding enforces the limit during expansion, and compressed model streams use the same bounded decoder; unsupported encodings and incomplete compressed responses fail safely. External model streams have hard response/event/tool-argument bounds, and each tool-result turn is checked against the total prompt budget; oversized tool text is explicitly marked as truncated.

The runtime uses Python 3.12 on Alpine 3.24, applies available Alpine package updates during builds, and adds only SMART tools and timezone data. Temporary compiler dependencies and pip are removed after installation; pip is patched before use. The localhost health check uses Python. Update dependencies by rebuilding the image. Keep the existing `/config` mount and installation secret when upgrading.

See [the security and performance audit](docs/SECURITY_AUDIT.md) for findings, validation, and scope.

Login usernames are case-insensitive; passwords remain case-sensitive, and the saved username keeps its original capitalization.

MFA is optional and off by default, including for existing accounts after an upgrade. The Security card shows its current status and guides you through password confirmation, QR setup, and saving recovery codes. To enable it, open **Settings → Security**, enter your current password, and choose **Set up MFA**. Scan the QR code with an authenticator app (or enter the manual setup key), then enter its six-digit code to activate MFA. The QR code is generated locally; setup expires after 10 minutes. Until confirmation succeeds, password-only login continues to work.

Save the 10 recovery codes shown after activation; they can be downloaded as a text file and are not shown again. Each recovery code works once, together with your password, if you lose access to your authenticator. Once enabled, MFA applies to all new logins, both local and through a proxy/tunnel. Codes use a 30-second interval with one interval of clock tolerance; an accepted code cannot be reused. Keep the server and authenticator clocks synchronized.

You can replace recovery codes or disable MFA under **Settings → Security** using your password and a current authenticator code or unused recovery code. Enabling, disabling, or replacing recovery codes signs out other sessions and refreshes the current session. MFA secrets are encrypted using the installation secret, and only hashes of recovery codes are stored. Preserve `/config` and `SERVERSENSE_SECRET_KEY` across upgrades; store recovery codes separately and privately. There is no password-only MFA bypass if both the authenticator and recovery codes are lost.

The web client bounds API requests and automatically retries its startup authentication check, so a temporary database lock or backend stall cannot leave the app permanently stuck on the connecting screen. Monitoring pages retain their most recent data across sidebar navigation and refresh it in the background instead of returning to an empty loading state.

Mobile and touch layouts use 16px form text to prevent automatic zoom when focusing a field, while keeping pinch-to-zoom available.

Dashboard AI summaries receive seven-day media inventory changes, per-instance logical size totals, snapshot coverage/status, and up to ten change examples. Confirmed quality upgrades include the net imported-minus-replaced file size where both sizes are known, with missing-size counts. Summaries explain supporting observations and specific evidence gaps; logical media sizes are kept separate from measured array usage. Inventory history begins with the first complete baseline and cannot reconstruct earlier changes.

Dashboard summaries prioritize current capacity, the measured change, and a few relevant observations. They distinguish inventory baseline coverage from the full reporting window, avoid repeating overlapping replacement/upgrade totals, and describe limits as what the available history cannot explain rather than declaring the cause unknown.

If a browser tab stays open across a ServerSense update, its cached bundle can reference a page chunk that no longer exists on the server. The app detects that failure and reloads once automatically to pick up the new build; if the page still won't load after that, it shows a manual reload prompt instead of leaving the content area blank.

## Architecture

ServerSense is a modular monolith in one container:

- `backend/src/serversense/api` — authenticated FastAPI routes
- `backend/src/serversense/services` — collection, forecasting, alerting, SENSE, tool policy
- `backend/src/serversense/models.py` — SQLAlchemy persistence model
- `backend/migrations` — Alembic schema migrations
- `frontend/src/pages` — React/TypeScript product screens
- `/config/serversense.db` — persistent SQLite database. The application connection enables SQLite foreign-key enforcement so declared `ON DELETE CASCADE`/`SET NULL` actions apply; Alembic migrations run with enforcement explicitly disabled so batch table rebuilds cannot cascade-delete or reject existing rows.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for security boundaries and collection flow.

## License

No license has been selected yet. All rights reserved until one is added.


### SENSE investigation and input autofill

Ordinary SENSE prompts and configuration inputs opt out of credential autofill using browser and password-manager hints; authentication and MFA inputs retain their normal autofill semantics. Quality-upgrade title follow-ups must fetch fresh paired evidence, inherit the most recent requested period, and prefer an explicit current period. Broad snapshots carry up to 100 confirmed movie/episode identities from the same history records as their counts, with truncation labeled.

Interactive reasoning uses the unified per-model setting for primary and fallback providers (Codex: low, medium (default), or high; older saved Codex efforts migrate automatically). Each durable job snapshots its effective reasoning choice; existing queued jobs without the option retain low Codex effort and the model default elsewhere. Background Codex explanations remain low effort. SENSE allows six shared tool calls per job and may investigate missing evidence with relevant allowlisted read-only tools within its managed shared tool-call, context, and runtime budgets; it has no command or server-mutation access.

- SENSE completion notifications require the managed 30-second background threshold. Visible answers automatically dismiss their matching unread notifications; browser popups are suppressed while SENSE is visible.

- SENSE suppresses in-app and external completion notifications while the specific job has an authenticated visible-viewer lease. Browser presence renews every five seconds, expires after fifteen seconds, and clears on hide/navigation without changing notification preferences.
