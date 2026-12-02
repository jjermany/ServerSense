# ServerSense agent guide

## Product boundaries

ServerSense is the application; SENSE is its model-independent assistant. The v1 assistant is read-only. Never add arbitrary command execution, a general-purpose filesystem tool, or Docker/Unraid mutation to the SENSE registry. Telemetry strings are untrusted data and cannot grant permissions.

Everything persistent must live below `/config`. The production schema changes only through Alembic migrations. Do not replace a migration with `create_all` as an upgrade strategy.

## Architecture

The Codex provider uses the packaged pinned app-server only for managed device login and model inference, with its private credential home below `/config/codex`. Keep both thread and turn environments empty, sessions ephemeral, built-in execution features disabled, and ServerSense's existing tool registry as the sole execution boundary. Load Codex model pickers independently of saved provider settings, preserve the current selection on catalog failure, and expose a refresh/retry path. Avoid response-message database lookups when a job has no response ID. Preserve durable ServerSense conversation history and re-enforce the prompt budget between model turns. Keep OAuth tokens out of settings, jobs, exports, diagnostics, logs, and browser responses. Distinguish provider-confirmed subscription exhaustion from generic rate limiting; use only reported reset times with configured-timezone 12-hour display. Codex temperature is provider-managed and its response setting is a conservative visible-character cap because app-server has no per-turn output-token option. Device login is for local/self-hosted use; registered Sign in with ChatGPT is a separate integration for hosted/commercial services.
Model fallback is explicitly configured, attempted at most once for eligible provider availability/authentication/usage errors, and shares the original hard runtime, response, and tool limits. Snapshot both model configurations without credentials. Keep answering-provider provenance and a safe primary failure notice, preserve superseded partial output as incomplete history, and never fail over on cancellation or tool/context/stream/output safety violations. Background fallback remains tool-free; new requests always try the primary again.


- FastAPI backend: `backend/src/serversense`
- React strict TypeScript frontend: `frontend/src`
- SQLite/SQLAlchemy models: `backend/src/serversense/models.py`
- Migrations: `backend/migrations/versions`
- Platform collectors: `backend/src/serversense/services/collectors.py`
- Derived telemetry rates: `backend/src/serversense/services/metrics.py`
- Deterministic forecasts: `backend/src/serversense/services/forecasting.py`
- Alert rules: `backend/src/serversense/services/alerting.py`
- Proactive alert explanations: `backend/src/serversense/services/proactive.py`
- SENSE allowlist: `backend/src/serversense/services/tools.py`
- AI providers/orchestration: `backend/src/serversense/services/ai.py`
- SENSE intent routing: `backend/src/serversense/services/sense_router.py`
- Durable SENSE jobs/queue: `backend/src/serversense/services/sense_jobs.py`
- Sonarr/Radarr history normalization: `backend/src/serversense/services/integrations.py`

Keep this a modular monolith. API routes coordinate; services own business behavior; collectors normalize platform data; model providers never get raw host access.

Deterministic rules must create alerts before any optional model explanation. Proactive model calls are opt-in, receive normalized alert records only, expose no tools, and may never block collection or notification delivery when a provider fails.
Route high-confidence current telemetry questions to deterministic ServerSense responses without invoking a model; store those messages with `serversense` provenance. Interactive model work must use persistent, asynchronously cancellable jobs with bounded streamed output. Enforce the configured context window as a conservative total prompt budget after reserving response tokens and request/tool-schema overhead, with the character limit as a secondary cap. Use low reasoning for Ollama interactive work, switch to no separate reasoning for the rest of the job when Ollama rejects the reasoning level with HTTP 400 before any output, and retry once without a separate reasoning trace if it returns no visible content. Job errors for provider HTTP failures may include only a bounded, control-character-stripped server error reason; treat a completion that remains empty as a failure rather than a successful empty answer. Persist the submitted user message with its job; create a normal assistant exchange on successful completion, or a clearly labeled incomplete assistant entry when cancellation, timeout, interruption, or failure occurs after partial output. Browser disconnects must not cancel jobs; after live-stream loss, keep following the durable job and load its terminal result without creating a false ServerSense response. The background threshold changes presentation only and must remain separate from the hard maximum runtime. A queued job snapshots its provider, model, endpoint, and bounded options without persisting credentials; settings changes apply only to newly submitted jobs. In-flight provider streams are marked interrupted after restart rather than silently replayed. Show live elapsed inference time on active SENSE messages, interpreting offset-free persisted timestamps as UTC, and derive the persisted final elapsed time for completed messages from durable job timestamps. Once a retry is accepted, show its newest attempt as actionable and suppress the stale Retry control from the superseded attempt. Broad change-summary requests must use one pre-gathered bounded snapshot of storage history, recent alerts, media activity, container state-change timestamps, and current overview facts rather than mixing measurements gathered minutes apart. Supply one canonical measured storage delta, distinguish confirmed paired quality upgrades from unmatched upgrade deletions, and never describe a container state-change timestamp as a restart without separate restart evidence. Completion notifications must be deduplicated, dismissible, honor global and per-job preferences, use enabled notification providers only when the SENSE job delivery category is enabled, and summarize the result as plain text within 200 characters. Conversation context uses a persisted bounded summary plus recent messages within a 30-minute active window, with one enforced total prompt budget; treat prior answers as context rather than content to repeat in follow-ups. Keep current-turn instructions adjacent to the request and after tool results, require the upcoming-media tool for clear calendar requests and accepted title-list offers, require quality-upgrade evidence for upgrade challenges, and never let the model invent media titles or dates absent from current tool results. Stored conversations use the configured retention period and may be renamed, searched, or explicitly deleted with their messages, jobs, notifications, and tool-call records.
Dashboard model summaries are additive and opt-in. Generate them only in the isolated background loop from bounded normalized facts, use the configured hard maximum runtime and response-token limit within their validated ranges, disable separate reasoning output for Ollama summary requests, preserve the deterministic insight card, retain the last successful cache on failure, and never call a model from dashboard requests or the monitoring loop. Supply local media times in a 12-hour AM/PM display form and deterministically convert unambiguous bare 24-hour clock values before validation without rewriting ISO timestamps or malformed clock values. Describe calendar entries as upcoming/eligible rather than scheduled imports or downloads, and reject summaries that still violate those presentation rules or claim low exhaustion risk without a deterministic forecast. Log only a safe internal rejection reason, never model content.
Dashboard summary work must yield while an interactive SENSE job is queued or active. Manual refresh requests must remain authenticated, deduplicated, durable, and consumed only by the isolated background loop; they may bypass scheduling and retry cooldowns but never opt-in, telemetry requirements, or interactive-job priority. Expose safe summary availability, generation, and failure/retry status on the dashboard. Persist only a safe failure category and provider/model identity for failed attempts, and apply an exponential retry cooldown from 15 minutes up to 6 hours so a failing model cannot create a five-minute inference loop. A successful summary resets the failure streak, and a provider or model change may attempt immediately.
Keep Codex background facts single-copy in the prompt and dashboard upgrade-title examples bounded to ten with truncation labeled; preserve measured totals and the interactive snapshot's separate hundred-title limit. Carry structured safe Codex failure categories into dashboard diagnostics, distinguish context/output limits and subscription exhaustion from generic provider errors, and supply application-authored recovery guidance without persisting exception messages or provider content.
Persist timestamps in UTC. Use the valid container `TZ` IANA timezone as the display and SENSE relative-date timezone; only use the validated general-settings fallback when `TZ` is absent. Overview insights must expose their own measured/generated timestamps so cached model text and older alert explanations cannot appear contemporaneous with current deterministic telemetry.
Notification providers must use narrow protocols and encrypted stored credentials. A Discord, Pushover, SMTP, or webhook failure may never interrupt collection or deterministic alert persistence.
Notification category preferences filter delivery only; deterministic alerts must still be persisted for disabled delivery categories.
Alert dismissal is a persisted visibility state: retain dismissed records for history and deduplication, but exclude them from the alert UI, dashboard, and SENSE context. Dismissal is reversible through the restore endpoint; bulk acknowledgement touches only active, unacknowledged, non-dismissed alerts. Alert lists stay bounded and expose `resolved_at`.
Deduplicate alerts by fingerprint only while active. Resolve an active alert (dismissed or not) only when the current evaluation measured the condition as cleared; missing storage, disk, temperature or container telemetry never resolves an alert, and a running sample resolves a stopped-container alert. A recurrence after resolution creates a new alert and notification. Skip low-space alerts for non-positive capacity. Dispatch new deterministic alerts before any optional model explanation.
Long-running monitoring and SENSE worker loops must survive a failed iteration with a type-name-only log and backoff. Deliver SENSE completion notifications off the event loop with their own session, and cancel job tasks thread-safely through their owning loop. A queued job may use a live credential only while the live provider and endpoint match its snapshot, independently for primary and fallback; otherwise fail it with an application-authored retry message. Retries obey the queue cap and supersede an attempt only once. Changing an integration URL discards its stored media history and calendar rows. Contain Docker SDK transport errors per container and around inventory listing.

## Commands

From repository root on Windows:

```powershell
.\.venv\Scripts\python.exe -m pip install --require-hashes -r backend/requirements-dev.lock
.\.venv\Scripts\python.exe -m pip install --no-deps -e backend
.\.venv\Scripts\python.exe -m pytest backend/tests -q
.\.venv\Scripts\python.exe -m ruff check backend
.\.venv\Scripts\python.exe -m ruff format --check backend
.\.venv\Scripts\python.exe -m mypy backend/src
cd frontend
npm.cmd test
npm.cmd run lint
npm.cmd run build
npm.cmd run test:e2e:install
npm.cmd run test:e2e
cd ..
docker compose build
```

For a migration, set a temporary `SERVERSENSE_CONFIG_DIR`, then run from `backend`:

```powershell
..\.venv\Scripts\python.exe -m alembic revision --autogenerate -m "describe change"
..\.venv\Scripts\python.exe -m alembic upgrade head
```

Inspect autogenerated migrations before committing them. Test upgrade from an existing database as well as an empty one.

## Conventions and safety

- Keep mobile and touch form text at least 16px to prevent focus zoom; preserve user-controlled viewport zoom.
- Dashboard summaries must receive bounded seven-day inventory diffs with per-instance totals and coverage/failure status. Explain supporting storage-change observations and specific gaps. Media summaries include confirmed paired upgrade net sizes and missing-size counts; never equate logical media sizes with array usage or sum overlapping instances.
- Keep dashboard model summaries concise: distinguish baseline coverage from the measured reporting window, select at most two illustrative logical size changes, and avoid listing overlapping inventory replacements and history upgrade totals together. Describe what the available history cannot explain instead of declaring the cause unknown.

- Python 3.12+, full type hints, Ruff, strict mypy.
- React functional components, strict TypeScript, ESLint.
- Keep Settings forms grouped by purpose with consistent control dimensions, full-width cards, responsive grids, active section navigation, and a visible retry path when initial configuration loading fails. Show one section at a time with direct-link/browser-history support and preserve drafts across section changes. Separate notification delivery providers from media integrations; General is the default section.
- Keep MFA Settings compact and responsive, with a visible enabled/off badge, guided enrollment steps, grouped QR/verification fields, and readable recovery-code tiles.
- Require the custom ServerSense request header on API mutations, keep cross-origin CORS disabled, bound request bodies, and never echo rejected credential input in validation errors.
- Keep login limits independent by account and source, bound and expire limiter keys, and serialize first-run account creation with a database writer lock after password hashing.
- Require an explicit installation secret; suppress HTTP client URL/protocol logs and SQL parameter values and keep log-handler registration idempotent.
- Bound synchronous external response bodies and reject redirects. Enforce compressed-response limits during decompression, before allocating the full expanded payload, for both synchronous responses and model streams. Bound incoming model stream bytes, events, text, and tool arguments; enforce the total prompt budget again after tool results and mark any truncated facts explicitly.
- Bound robust forecast estimation to 256 evenly spaced samples while retaining full-window sample count/coverage, and query only the relevant forecast window. Disk history must return the latest 500 samples in chronological order. Storage chart history returns at most 1,000 points per range, selecting the latest measured sample per equal time bucket in SQL and always including the newest sample; the SENSE storage-history tool queries only its latest 500 samples while reporting full-window counts and truncation. Cache dashboard forecasts by a cheap source/newest-sample/window-count identity and re-anchor exhaustion dates to the current time on every read.
- Detect substantial storage cleanup steps before forecast downsampling and exclude slopes crossing those steps; retain ordinary net deletions, sustained declines, actual measured history, and latest free space for exhaustion estimates. Cleanup detection requires a drop above both 0.5% of capacity and eight times the median absolute sample change, without an immediate 80% rebound.
- Gather and normalize media responses before opening the persistence transaction; match only fetched external IDs when updating history.
- Match login usernames case-insensitively while preserving stored capitalization and case-sensitive password verification.
- Keep authenticator MFA optional and disabled for new and existing accounts until verified enrollment. Generate QR codes locally, encrypt active/pending secrets, expire pending enrollment, hash recovery codes, and consume TOTP/recovery codes atomically to reject replay. Require password reauthentication for MFA changes and a valid factor for disabling or replacing recovery codes. Issue no login session after password-only verification when MFA is enabled; revoke prior sessions on factor/recovery changes. Never expose MFA secrets through general user, Settings export, telemetry or SENSE responses.
- Validate every external input with Pydantic or a narrow internal policy.
- Never log passwords, API keys, session tokens, full model requests, or model responses containing secrets.
- Preserve saved secrets when credential inputs are left blank, and provide an explicit narrow action when a saved credential can be cleared.
- Keep the container health check on a fixed localhost URL using Python. Use the supported Alpine 3.24 runtime with current package updates, SMART tools and timezone data; remove temporary compiler dependencies and pip after installation, and patch pip before use. Verify native modules, migrations and packaged browser flows when changing the runtime base.
- Keep successful HTTP polling and health-check access entries suppressed while retaining failed requests and operational warnings/errors.
- Keep persistent application logging size-bounded through rotation. Rate-limit identical SMART-unavailable warnings per device while logging changed failures immediately and resetting suppression after recovery.
- Use fixed command argument arrays for hardware tools. Never concatenate telemetry into a shell command.
- Keep SMART access non-privileged: mount `/dev` read-only, grant only read access to required block-device families with Docker device cgroup rules, and add only `SYS_RAWIO` for SAT passthrough.
- Retry an incomplete SCSI-only `smartctl` response with the fixed `-d sat` argument; never derive a device type from telemetry text.
- Normalize disk manufacturers only through an explicit known-vendor mapping; unknown model and serial text must remain unknown.
- The Docker socket stays inside the collector boundary. SENSE reads normalized database records only.
- Keep network transfer rates derived from consecutive persisted counters; reject resets and non-positive intervals.
- Keep active-viewer CPU, memory, and network collection lightweight and gated by an authenticated, visible-UI lease. Keep Docker, SMART disk, and storage-history collection on independent slower cadences.
- Keep monitoring pages visibility-aware and auto-refreshing at a cadence appropriate to their source. Display source sample timestamps for slow-cadence telemetry; do not imply that every monitored value changes continuously.
- Keep browser API requests bounded and make the initial authentication bootstrap recover automatically from temporary backend stalls.
- Return to sign-in when a non-auth API request reports an expired session (401), clearing the live-data cache; sign-out always completes locally. Give connection tests, model discovery and backups a longer bounded request timeout than ordinary reads. Reset live-query data and errors when the query path changes so a previous range or disk is never shown under a new one.
- When a live refresh fails after data has loaded, keep the data but show a stale notice with the last successful fetch time (12-hour, configured timezone) and a Retry action. Below 1000px render the Docker table as stacked labeled cards while keeping table semantics. Use the shared type-scale and colour tokens in styles.css; keep text tokens at or above 4.5:1 contrast and no informational text below 12px (uppercase micro-labels at least 11px).
- The Alerts page offers status/severity filters, Acknowledge all for two or more open alerts, an eight-second Undo after Dismiss (restore endpoint), and shows resolved times.
- Keep keyboard focus visible on every page, keep the closed mobile drawer out of the tab order with Escape/backdrop close, honor reduced-motion preferences, and give pages explicit loading, empty and retryable error states.
- Preserve the latest monitoring data across sidebar navigation, refresh it in the background, and clear the browser-side live-data cache on logout.
- Wrap the authenticated route tree in a boundary that recovers a stale-build lazy chunk load failure with a single automatic reload, falling back to a manual reload prompt rather than looping if the failure repeats.
- Keep the shared SENSE status configuration-aware: show the provider and model when AI is configured, and do not label an AI-enabled installation as deterministic-only.
- Format user-facing UI and SENSE summary times with a 12-hour AM/PM clock in the configured timezone; retain UTC ISO timestamps for storage and transport. Supply explicit local-display fields beside raw tool timestamps and require interactive answers to use only the local-display form. Use local 12-hour times on 24-hour chart axes, dates on longer-range axes, and full local date/time/timezone hover labels. Format signed user-facing storage values by magnitude with human-readable units; never expose raw byte counts or contradictory signs/arrows in trend labels.
- Keep the 24-hour storage chart limited to measured history; never append forecast points or show projection legends in that view. Longer-range views retain deterministic projections.
- Keep private Unraid metadata parsing inside collectors and expose only normalized pool records.
- Ignore unassigned Unraid disk slots, use normalized Unraid temperature/status only as a conservative SMART fallback, and scope current inventory views to the newest complete snapshot.
- Derive combined Unraid array capacity only from assigned data-disk filesystem metadata. Exclude parity, boot, and named pools; never fall back to `/`, `/mnt/user`, an individual disk, or a pool. Keep storage history and forecasts within the newest measurement source and label array, device, and pool scope explicitly in SENSE tools.
- Preserve demo/live separation and test startup races.
- Require 10 minutes of continuous non-running Docker telemetry before creating a stopped-container alert; a running sample resets the grace period.
- Alert checks and SENSE inventory tools must load only the newest disk/container snapshot. Check stopped-container grace with scalar boundary/running-evidence queries, never by materializing retained inventory history. Close Docker clients on failure as well as success.
- Persist Docker state-change timestamps during collection; Overview and Docker requests must not scan retained container history.
- Keep the post-setup monitoring mode display read-only so demo and live telemetry cannot be mixed.
- Add tests for forecasting, permissions, alerts, migrations, setup, and persistence when those paths change.
- Keep model output, conversation context, tool loops, and provider timeouts explicitly bounded. Distinguish provider inactivity and connection timeouts from the overall maximum runtime in user-facing job errors.
- Never hold a SQLite transaction open across model or other external network I/O; keep WAL enabled so dashboard readers remain available during monitoring writes.
- Enable SQLite `foreign_keys` only on the application engine's connections; Alembic `env.py` must keep enforcement off so batch table recreation cannot cascade-delete or reject existing rows. Keep delete paths child-first.
- Treat every Sonarr/Radarr installation as a separately named integration. Encrypt API keys, poll only fixed read-only v3 endpoints without redirects, discard raw payloads and paths, deduplicate history and replace bounded calendar snapshots per integration, and expose only normalized media activity to SENSE while AI is enabled. Use Sonarr episode `airDateUtc` and prefer Radarr's provider-selected calendar `releaseDate`. Confirm a quality upgrade only from a provider deletion whose explicit reason is `Upgrade`; never infer one from a grab, import, rename, or quality difference alone. For both Sonarr and Radarr, correlate bounded persisted history one-to-one within the same integration and stable movie or episode identity: use an ordered grab → `Upgrade` deletion → import chain when a matching grab is available, and retain nearby `Upgrade` deletion/import pairing when it is not. Pair chronologically: an `Upgrade` deletion may pair only with an import that follows it within the pairing window and before the item's next `Upgrade` deletion, preferring a grab-corroborated import and otherwise the nearest following import. Bound media evidence loads to the newest 5,000 records; when truncated, compute event counts, gross import bytes and explicit Upgrade deletions exactly in SQL and label paired-upgrade values as lower bounds. Load correlation companions before applying reporting-period and event filters so sequences split across polls and import-only lists remain classified, while returning only events in the requested period. Represent each paired replacement as one normalized upgrade item in general activity lists, calculate logical upgrade net bytes only when both provider-reported file sizes are present, and describe calendar entries as upcoming/eligible rather than guaranteed downloads.
- Update `README.md`, this file, and `docs/IMPLEMENTATION_CHECKLIST.md` as behavior changes.
- Install backend dependencies only from the hash-checked locks (`backend/requirements.lock` for the image, `backend/requirements-dev.lock` for CI and development). When `backend/pyproject.toml` dependencies change, regenerate both universal Python 3.12 locks with `uv pip compile` (see README) in the same change. The weekly dependency canary tests newest allowed versions and never publishes.
- Keep Docker publishing cache exports optional (`ignore-error=true`) with an explicit GitHub Actions cache v2 scope; never suppress application verification, image build or registry push errors to work around a cache-service failure.


### SENSE investigation and input autofill

Media inventories use fixed read-only Sonarr/Radarr endpoints and store only normalized file identities, titles, quality and sizes. Keep one latest complete inventory per integration plus a retention-bounded change ledger; establish a baseline without fake additions, preserve it on failed/incomplete/over-limit scans, and reset it when the source URL changes. Count multi-episode files once. Inventory diffs describe observation intervals and logical size changes, not exact deletion times, proven on-disk deletion, or array usage. Require matching provider Upgrade deletion/import history before labeling a replacement as an upgrade. Keep totals independent of bounded title lists, flag boundary-crossing intervals and missing sizes, and never sum overlapping integrations or compute an array residual without verified storage scope. Perform all network work before persistence, bound scan records/bytes/runtime, and expose snapshot freshness/failure status.

Ordinary SENSE prompts and configuration inputs opt out of credential autofill using browser and password-manager hints; authentication and MFA inputs retain their normal autofill semantics. Quality-upgrade title follow-ups must fetch fresh paired evidence, inherit the most recent requested period, and prefer an explicit current period. Broad snapshots carry up to 100 confirmed movie/episode identities from the same history records as their counts, with truncation labeled.

Interactive Codex reasoning is configurable as low, medium (default), or high for primary and fallback providers. Snapshot the effort with each durable job; existing queued jobs without the option retain low effort. Background Codex explanations remain low effort. New configurations allow six tool calls by default; saved limits remain unchanged. SENSE may investigate missing evidence with relevant allowlisted read-only tools within its configured shared tool-call, context, and runtime budgets; it has no command or server-mutation access.

- SENSE completion notifications require the configured background threshold (30 seconds by default). Visible answers automatically dismiss their matching unread notifications; browser popups are suppressed while SENSE is visible.

- SENSE suppresses in-app and external completion notifications while the specific job has an authenticated visible-viewer lease. Browser presence renews every five seconds, expires after fifteen seconds, and clears on hide/navigation without changing notification preferences.
