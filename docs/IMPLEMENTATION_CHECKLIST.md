# ServerSense v1 living checklist

Last updated: 2026-10-21

## Foundation

- [x] FastAPI modular backend and OpenAPI routes
- [x] React strict-TypeScript frontend with responsive dark UI
- [x] SQLite data model for required core entities
- [x] Alembic initial migration
- [x] local administrator, Argon2 password hashing, cookie session, logout
- [x] encrypted AI credential storage
- [x] realistic isolated demo mode
- [x] multi-stage single-container Docker build and Compose
- [x] persistent `/config` layout
- [x] guided welcome, administrator, monitoring mode, and optional-AI setup flow
- [x] live-mode first-launch default with a browser-verified, non-bypassable monitoring selection step
- [x] functional Monitoring and Integrations settings navigation with mode status and webhook controls
- [x] consistent full-width responsive Settings layout with grouped AI controls, active sticky section navigation, resilient loading/retry states, and inline summary timing guidance
- [x] Purpose-focused Settings sections with General landing view, direct links/history, preserved drafts, separate notification/media configuration, AI quick links, uniform controls, and responsive navigation

## Monitoring and intelligence

- [x] Hourly complete Sonarr/Radarr inventories and durable retained file-change ledger, with baseline/failure safety, multi-episode deduplication, bounded history correlation, observation-window-aware SENSE totals, and Settings freshness/status

- [x] Linux system and capacity collector abstraction
- [x] Unraid detection and `disks.ini` adapter
- [x] fixed-argument JSON `smartctl` collection
- [x] non-privileged SMART device rules/SYS_RAWIO, SAT retry, and JSON field fallbacks
- [x] conservative known-vendor manufacturer normalization with unknown fallback
- [x] restricted Docker inventory collector
- [x] scheduled collection and retention cleanup
- [x] deterministic 7/30/90-day robust forecasting
- [x] dashboard summary explanation of large recent cleanups, separate from forecasts, with whole-number amounts
- [x] cleanup-aware deterministic growth estimation excluding slopes across substantial bulk deletions, with current measured free space and unchanged measured history
- [x] dashboard with timezone-aware overall/source update times, range-aware local-time/date storage chart labels and hover timestamps, signed human-readable growth rates, disk cards, Docker table
- [x] 24-hour storage chart excludes future forecast points and projection legends while longer-range views retain projections
- [x] metric-driven storage, forecast, SMART, temperature, and container rules with a 10-minute stopped-container grace period
- [x] alert and SENSE inventory queries independent of retained-history memory size, scalar stopped-grace evidence checks, removed-device alert exclusion, successful empty Docker inventories, and Docker client cleanup after failures
- [x] Unraid array/parity state, disk/cache inventory, and available APC UPS data
- [x] Disks page groups drives into Array, Pools, Cache and Flash
- [x] combined array capacity from assigned data disks only, with explicit SENSE scope and incompatible legacy-source isolation
- [x] persisted per-container CPU, memory, health, restarts, and uptime
- [x] configurable alert thresholds, persistent acknowledgement/dismissal, and per-category encrypted generic webhook, Discord, Pushover, and SMTP email delivery
- [x] alert API exposes `resolved_at`, bulk acknowledge-all for active unacknowledged visible alerts, and restore (undo dismiss), with a bounded newest-200 list
- [x] daily retention cleanup and old storage sample downsampling
- [x] normalized Unraid pool detail and reset-safe calculated network transfer rates
- [x] array card beside the pools on the Storage page, and expandable Disks groups with a Needs attention list for large arrays
- [x] authenticated visible-viewer lease with 5-second CPU/network sampling, visibility-aware refresh across monitoring pages, source sample timestamps, and independent Docker, SMART, and storage cadences
- [x] container `TZ` precedence with validated Settings fallback and shared timezone-aware frontend formatting
- [x] case-insensitive username login for existing accounts, preserving saved capitalization and case-sensitive passwords
- [x] polished MFA Settings with status badges, compact guided setup, responsive QR/verification layout and recovery-code tiles
- [x] optional authenticator MFA, locally generated QR/manual setup, encrypted expiring enrollment, verified activation, two-step login, atomic replay protection, single-use recovery codes, reauthenticated management and session rotation; migration leaves existing accounts opted out
- [x] bounded browser API requests and recoverable startup authentication retries after temporary backend stalls
- [x] collection-time Docker state-change tracking with constant-size Overview and Docker reads independent of retained history
- [x] stale-while-refresh monitoring-page data across sidebar navigation with cache clearing on logout
- [x] authenticated-shell route boundary that recovers a stale-build lazy chunk load failure with one automatic reload, falling back to a manual reload prompt if the failure persists

## SENSE

- [x] read-only allowlisted structured tool registry
- [x] built-in deterministic no-model mode
- [x] OpenAI-compatible tool-calling provider
- [x] Codex ChatGPT-subscription provider with managed device-code Settings login/cancel/logout, private persistent `/config/codex` credentials, pinned Alpine-compatible runtime, durable streamed SENSE conversations, model catalog/access test, provider-reported usage/reset windows, safe exhaustion errors, and environment-free ephemeral inference limited to the existing read-only registry
- [x] Automatically loaded primary/fallback Codex model dropdowns with preserved selections and refresh/retry; terminal streams safely handle jobs without a response message
- [x] Independently configured fallback provider/model with encrypted credentials and connection testing; single availability/usage failover within the original job runtime, immutable credential-free queued snapshots, answering-model provenance, incomplete primary partial history, and tool-free optional background fallback

- [x] Ollama native `/api/chat` with dynamic per-request `num_ctx` (8K/16K/32K steps capped by model maximum, loaded-context reuse, monotonic within a job), bounded NDJSON streaming and object tool arguments, `/v1` fallback for v1-only servers, a no-think retry for rejected think values and empty responses, bounded provider HTTP error reasons, and suppressed reasoning for short background responses
- [x] encrypted provider key, health test reporting detected context, enforced detected-context prompt budget, ServerSense-managed tuning (no context/temperature/tool settings), automatic Ollama/OpenAI-compatible context detection with a bounded short-lived cache, reactive context-overflow retry with safe `ProviderContextLimitError` messages, curated-context fallback when tool schemas do not fit, unified capability-aware reasoning setting, and a model-info endpoint
- [x] explicit removal of a previously saved AI provider API key without resetting other AI settings
- [x] conversation/message/tool-call persistence
- [x] user-initiated conversation deletion and current-turn-grounded follow-ups that avoid prior-answer repetition
- [x] prompt-injection boundary and no arbitrary shell/action tools
- [x] SSE streaming, user-facing activity, and restored conversation selection UI
- [x] token-level provider streaming, authenticated request cancellation, bounded recent context, output limits, and 30-day conversation cleanup
- [x] opt-in proactive LLM explanations layered on deterministic events with safe fallback
- [x] AI-only, multi-instance Sonarr/Radarr history collection with encrypted keys and normalized records
- [x] bounded media summaries and title follow-ups filterable by configurable instance name, with explicit configured-timezone 12-hour display values for user-facing SENSE timestamps
- [x] provider-confirmed Sonarr/Radarr quality upgrades with bounded one-to-one grab → `Upgrade` deletion → import correlation across polling cycles and report filters, safe nearby deletion/import fallback, false-positive guards, single-event normalization, evidence-required follow-ups, provider-size-based logical net change, and normalized upcoming calendars using Sonarr episode air times and Radarr's selected calendar release date
- [x] packaged browser test retries once in CI against a fresh installation, with failure traces retained
- [x] live Unraid array capacity on dashboard/Storage tiles and SENSE answers, independent of hourly history
- [x] user-selected AI response timeout (30 seconds to 60 minutes) with a seconds/minutes unit, isolated from monitoring-cycle alert explanations
- [x] additive opt-in cached AI dashboard summary with isolated scheduling and database transactions, SQLite WAL reader/writer concurrency, managed runtime/output bounds, suppressed Ollama reasoning traces, safe failure diagnostics, deterministic fallback, 12-hour local times, and validated storage/media claims
- [x] Authenticated deduplicated durable dashboard-summary refresh that bypasses schedule/cooldown through the isolated worker, retains interactive priority and cached insights, and exposes safe availability/failure/retry status
- [x] Single-copy compact Codex background snapshots with ten labeled upgrade-title examples, preserved counts, enforced context safety, and structured safe provider failure categories with dashboard recovery guidance
- [x] deterministic intent router with explicit ServerSense/SENSE AI provenance, configuration-aware sidebar status, and no-model factual telemetry responses
- [x] persistent bounded FIFO AI job queue with immutable model snapshots, explicit cancel/retry, uninterrupted post-threshold streaming, and restart interruption recovery
- [x] provider model discovery with a selectable detected-model dropdown, minimal-generation health test, native-tool capability hints, and curated-context fallback
- [x] OpenAI-compatible model discovery accepts documented `/v1` base URLs such as Grok's `https://api.x.ai/v1`, reads object-shaped capability metadata, and reports authentication or model-list failures without exposing secrets
- [x] Fallback setup can save a provider connection before a model is chosen, discover fallback models, and reuse the primary API key when both connections share a provider and endpoint
- [x] conversation summaries, structured references, model/provider message provenance, rename, search, configurable retention, and cascade deletion
- [x] separate background and hard-runtime settings, total context/telemetry budgets, retention/tool compatibility, timing diagnostics, UTC-safe live/persisted per-message elapsed time, and Ask SENSE job UI
- [x] partial-response preservation for timeout/cancel/failure/interruption, explicit provider-inactivity/connection versus overall-runtime error details, plus deduplicated global/per-job long-running notifications, dismissible in-app notices, and category-controlled delivery of 200-character plain-text result summaries through configured notification providers
- [x] thorough compact dashboard summary prompt (at most 12,000 fact characters), AI error alerts with a default-on notification category, and model-server HTTP status/reason shown for failed summaries
- [x] cached dashboard summaries yield to interactive SENSE work and persist safe failure categories with a 15-minute-to-6-hour exponential retry cooldown
- [x] 5 MB application-log rotation with five retained backups and per-device rate limiting for unchanged SMART-unavailable warnings
- [x] deterministic conversion of unambiguous bare 24-hour clock values in cached dashboard summaries before final presentation-policy validation
- [x] responsive Ask SENSE conversation history and message layout with durable-job recovery after live-stream loss, a single notification control per active job, no stale Retry action after a replacement attempt is accepted, and broad change summaries grounded in one pre-gathered storage/alert/media/container/overview snapshot with a canonical storage delta, explicit upgrade classification, and conservative container state-change wording
- [x] direct read-only telemetry access while a long SENSE AI analysis remains active
- [ ] embedded model download/runtime workflow (external Ollama-compatible local endpoints work)

## Production readiness

- [x] backend unit/API/persistence/forecast/policy/alert tests
- [x] backend Ruff and strict mypy clean
- [x] frontend lint and production TypeScript build clean
- [x] README, architecture, agent guidance, Unraid guide/template draft
- [x] frontend component tests
- [x] checked-in fresh-container Chromium E2E for setup, routes, SENSE, and mobile navigation
- [x] sanitized diagnostics bundle, SQLite backup endpoint/UI, and individually testable alert integrations with visible progress and results
- [x] production Docker build, health, setup, route, stream, and recreation verification
- [x] quiet production access logging that suppresses successful polling while retaining failed requests and operational warnings/errors
- [x] GitHub Actions verification gate and GitHub Container Registry publishing on push
- [x] scoped GitHub Actions cache v2 with non-blocking cache exports; build, verification and registry-push failures remain fatal
- [x] Docker publishing prefers the public `mirror.gcr.io` Hub cache and retries the BuildKit bootstrap image after anonymous Hub rate limits
- [x] Browser-test image builds prefer the same Hub cache and retry Dockerfile base-image pulls after anonymous Hub rate limits
- [x] opt-in read-only library scans measure title folders and subfolders and expose logical library size changes to SENSE without paths or a filesystem tool
- [x] library folders can be typed Movies, TV or Music; audio files are their own category and a music library lists artist folders with albums as subfolders
- [x] opt-in storage usage scan: per-share and top-folder allocated sizes with hardlinks counted once, cross-share hardlink and same-size duplicate evidence, array reconciliation for the Unraid disk layout, bounded and interruptible on its own loop, exposed to SENSE (`get_share_usage`) and the Storage page
- [x] read-only qBittorrent and Plex integrations that identify removable downloads from seed time, import history, library copies on disk and Plex use, exposed to SENSE (`get_download_cleanup`), with a self-checking delete command the administrator runs, and a separate list of leftovers no connected app knows; SENSE follow-ups about a listed download re-gather the results, can look one up by name, and explain the 30-day rule for downloads no qBittorrent seeds
- [x] opt-in deletion of selected downloads (read-only by default): typed confirmation, every check repeated right before each removal, torrents removed through qBittorrent, progress, stop and skip reasons, never available to SENSE
- [x] storage scan progress with an estimated percentage and phase in Settings and on the Storage page
- [x] Settings → Integrations shows apps, library folders and scan settings as compact status rows that open one form at a time
- [x] every other Settings section uses the same rows: models, ChatGPT account and AI features, notification providers saved one by one, alert thresholds beside their delivery switch, MFA, general facts and maintenance
- [x] folder picker for the storage scan path, and a read-only storage warning that names the container mapping to change
- [x] Settings library paths open a bounded directory picker for the signed-in administrator
- [x] migration upgrade/downgrade/upgrade round trip
- [x] Python and npm dependency audits report no known vulnerabilities
- [x] browser visual QA at desktop/mobile sizes and axe scans for setup and dashboard
- [x] security review of secrets, tools, subprocesses, sessions, rate limits, and prompt data
- [x] final criterion-by-criterion audit

- [x] authentication hardening: independent bounded account/source limits, bounded credentials, constant-cost unknown-user password verification, serialized setup, and expired session cleanup
- [x] API request header protection, same-origin browser access, bounded body size/time, redacted validation errors, and anti-framing/content-sniffing headers
- [x] explicit installation secret, validated HTTP endpoint syntax, suppressed secret-bearing HTTP client logs, and idempotent log handlers
- [x] bounded model stream/event/tool payloads and prompt-budget enforcement after tool results
- [x] bounded cached forecast estimation, relevant-window queries, current disk-history selection, and normalized media gathering before database writes
- [x] storage chart history capped at 1,000 bucketed measured points per range, SQL-limited latest-500 SENSE storage history with full counts, identity-keyed dashboard forecast cache, and bounded media evidence with exact SQL totals and labeled truncation
- [x] chronological one-to-one upgrade pairing so plain re-imports cannot displace the actual replacement
- [x] SQLite foreign-key enforcement on application connections with migrations running enforcement-off
- [x] production image audit with zero known OS/Python findings on updated Alpine 3.24; native modules, migrations and packaged browser flow verified; historical Debian findings retained without ignore rules
- [x] decompression-time response limits for HTTP and model streams, with compressed-bomb allocation and chunk-boundary regression coverage


### SENSE investigation and input autofill

- [x] Mobile and touch form text uses 16px to prevent focus zoom while preserving pinch-to-zoom.
- [x] Dashboard summaries receive seven-day inventory changes, per-instance size totals and coverage/failure status with ten bounded examples; paired upgrade summaries expose known net sizes and missing-size counts separately from array usage.
- [x] Dashboard summary guidance favors concise observations, explicit baseline/reporting-period coverage, and specific evidence limits; avoids overlapping replacement/upgrade recaps and blanket unknown-cause conclusions.
- [x] Dashboard summaries state when an instance had no file changes and how many changes or upgrades lack a recorded size, and never call an array drop unexplained when a cleanup explains it.

Ordinary SENSE prompts and configuration inputs opt out of credential autofill using browser and password-manager hints; authentication and MFA inputs retain their normal autofill semantics. Quality-upgrade title follow-ups must fetch fresh paired evidence, inherit the most recent requested period, and prefer an explicit current period. Broad snapshots carry up to 100 confirmed movie/episode identities from the same history records as their counts, with truncation labeled.

Interactive reasoning uses the unified per-model setting (Codex: low, medium (default), or high) for primary and fallback providers. Snapshot the effective choice with each durable job; existing queued jobs without the option retain low Codex effort. Background Codex explanations remain low effort. SENSE allows six managed tool calls per job and may investigate missing evidence with relevant allowlisted read-only tools within its managed shared tool-call, context, and runtime budgets; it has no command or server-mutation access.

- [x] SENSE completion notifications require the managed 30-second background threshold. Visible answers automatically dismiss their matching unread notifications; browser popups are suppressed while SENSE is visible.

- [x] SENSE suppresses in-app and external completion notifications while the specific job has an authenticated visible-viewer lease. Browser presence renews every five seconds, expires after fifteen seconds, and clears on hide/navigation without changing notification preferences.

### Reliability and safety fixes

- [x] Alerts resolve when a current measurement shows the condition cleared; missing telemetry never resolves; recurrence after resolution (including after dismissal) creates a new alert and notification; zero-capacity samples never create low-space alerts.
- [x] Deterministic alert notifications are dispatched before optional SENSE explanations.
- [x] Monitoring, retention cleanup, interrupted-job reconciliation and SENSE job scheduling survive failed iterations with safe logging and backoff; large cleanup deletes are chunked below SQLite's parameter limit.
- [x] SENSE completion notifications are delivered off the event loop with a dedicated session; job cancellation from sync routes is thread-safe.
- [x] Queued jobs never send a live credential to a provider endpoint that changed after queueing (primary and fallback checked independently).
- [x] Retries respect the queue limit and cannot supersede the same attempt twice.
- [x] Changing an integration URL discards its stored media history and calendar rows.
- [x] Docker SDK transport timeouts/connection errors degrade one container's stats or the inventory instead of aborting collection.
- [x] session-expiry return to sign-in, resilient sign-out, longer bounded timeouts for slow admin actions, path-scoped live queries, retrying timezone load, and loading/empty/retry states on Alerts, Docker and Dashboard
- [x] global visible focus, accessible mobile drawer (hidden from tab order, Escape/backdrop close), reduced-motion support, larger touch targets, neutral status tone for transitional container states
- [x] stale-fetch notice with last successful update time and Retry on live pages; stacked mobile Docker cards; shared type scale and accessible colour tokens
- [x] Alerts page status/severity filters, Acknowledge all, Undo dismiss, resolved timestamps; SENSE conversation announced as a polite log without per-token announcements
- [x] hash-checked universal backend dependency locks for the image and CI, plus a weekly non-publishing canary against newest allowed versions
- [x] alert evaluation reuses the cached storage forecast instead of reloading the 30-day sample window
