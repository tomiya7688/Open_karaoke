# Python Analysis Service (Issue #5)

## Implemented boundary

Rust Core owns process startup, the public Job IDs, polling, cancellation, and failure reporting.
Python is an offline worker; it is never called from an audio callback. The service uses FastAPI,
Pydantic and Uvicorn. Startup imports no ML runtime and downloads no model weights.

Registered adapters are listed below. Listing a model is not proof that its optional runtime or weights are already installed.

| Role | Default / available model | Implementation |
|---|---|---|
| `mock` | `mock-v1` | Integration-test fixture |
| `stems` | `umxhq-vocals` | [Stem separation](stem_separation.md) |
| `lyrics` | `whisper-large-v3`, `whisper-large-v3-turbo` | [Lyric transcription](lyric_transcription.md) |
| `alignment` | `wav2vec2-ja-alignment` | [Lyric alignment](lyric_alignment.md) |
| `pitch` | `f0-ensemble-v1` | [Pitch / F0](pitch_analysis.md) |
| `events` | `vocal-event-fusion-v1` | [Vocal Events](vocal_events.md) |
| `notes` | `score-note-optimizer-v1` | [Score generation](score_generation.md) |
| `song` | `song-pipeline-v1` | [Full-song analysis](full_song_analysis.md): normalized WAV to bundle/asset export |

Individual roles remain available as separate Jobs. `song` composes six adapters in one worker
without enqueueing nested Jobs. Raw-input normalization, verified asset copies and atomic
SongStore registration are not yet composed into this endpoint. This is not a complete
import-to-karaoke product. See [Current status](current_status.md).
Only mock runs without analysis-specific dependencies. Song does not bypass model installation.

## Start

Development prerequisites: Rust stable, Python >=3.11, .NET 8 and PowerShell >=7.4.
Use the authenticated desktop/CLI launcher described in [Development](development.md) and
[Desktop session](desktop_session.md). Direct interactive `cargo run` is no longer the desktop
launch procedure: Core requires its session credential through inherited stdin.

`OPEN_KARAOKE_BIND` defaults to `127.0.0.1:32145`; non-loopback addresses are rejected.
Core resolves the interpreter in the order `OPEN_KARAOKE_PYTHON`, the bundled
`runtime/python/python.exe` beside its executable (`runtime_layout.rs`, #39 slice 39.1), then a
developer `python` on PATH. On Windows a venv `Scripts\python.exe` is a
redirector that re-spawns the base interpreter, so Core reads `home` from `<venv>\pyvenv.cfg` and
starts that interpreter directly as the venv (`__PYVENV_LAUNCHER__`); the handshake still requires
the spawned child PID and the session token (#82). Packaging the runtime and ML models is
still release work; no end-user manual Python installation is prescribed by this interface.

The Python child binds `127.0.0.1` on an OS-assigned port before publishing a readiness file.
Core checks child PID, instance UUID, protocol version 1 and authenticated health. Startup has
an explicit 30-second deadline. Local HTTP uses a 3-second timeout, no proxy and no redirects.
A fresh private worker bearer token is passed via the child environment, never the command line,
readiness file or public health response. This is distinct from the desktop-to-Core session
credential, which is passed over a pipe. Python rejects browser Origin headers and requests
larger than 64 KiB. Its private port is not a browser-facing web application.

## Public Core API

- `GET /health`: Core health, independent of Python.
- `GET /analysis/health`: authenticated child health, or 503 while unavailable/recovering.
- `GET /models`: registered model descriptors, forwarded by Core.
- `POST /model-installs`: starts installing a model package from the raw manifest body (202,
  `{"id", "state": "installing"}`). The download runs in a background thread; one install per
  id (a second one while running is 409 `model_install_busy`). `GET /model-installs/{id}` returns
  `installing` (with `downloaded_bytes` and `total_bytes` of the package files received so far),
  the last `failed`/`cancelled` result, or otherwise the saved state.
- `GET /model-packages`: user-placed model packages found under `models/<id>/manifest.json`,
  forwarded by Core. Discovery only reads the data file; see [Model Plugins](model_plugins.md).
- `GET /model-selection`, `POST /model-selection`: the saved per-role model choice (a built-in
  adapter or an `available` package), forwarded by Core. `POST` body is
  `{"role": "<role>", "model_id": "<id>"}`; omit `model_id` to clear. A model that is not
  selectable for the role is rejected with `model_not_selectable` (Core: 409), a malformed body
  with `invalid_request` (Core: 422). When a job request names no `model_id`, the saved choice
  picks the adapter (see below); an explicit `model_id` always wins.
- Existing `/jobs`, `/jobs/{id}`, `/jobs/{id}/cancel`, `/jobs/{id}/events` (SSE).

Use the authenticated request examples in [Core API](core_api.md) and
[Full-song analysis](full_song_analysis.md). GUI and Evaluator must not connect directly to the
Python port. All Core routes except public health require the launcher session token.

The Core ID differs from the private Python ID. Progress, stage, artifacts and terminal state
are mapped back to the Core job. Python errors keep a stable `code` and safe `message`; Core
uses the existing string error field (`code: message`) for backwards compatibility. Existing
framework-smoke jobs remain available. Core SSE sends an initial snapshot when subscribing.

## Private service contracts

`GET /health`, `GET /models`, `GET /model-packages`, `GET`/`POST /model-selection`, `POST /model-installs`, `GET /model-installs/{id}`, `POST /analysis/{role}`, `GET /jobs/{uuid}`,
`POST /jobs/{uuid}/cancel`, `POST /shutdown`. All require the private worker launch token.

Roles: `mock`, `stems`, `lyrics`, `alignment`, `pitch`, `events`, `notes`, `song`.
An analysis request contains optional `model_id`, optional `input_artifact`, and `options`.
Song requires a title and a normalized source WAV; missing input fails rather than publishing
an invented result. Unknown fields and invalid role-specific options fail validation.
Structured HTTP errors:

```json
{"error":{"code":"model_not_found","message":"Requested model is not registered","retryable":false}}
```

Snapshots include `instance_id`, `id`, `kind`, `model_id`, status, progress, stage, timestamps,
optional structured error, and artifact references. `model_id` is the adapter that actually ran;
`model_source` is `request`, `selection` (saved choice; package choices map to the manifest
`backend`, no package code runs), `default`, or `default_fallback` (the saved choice was not
usable, so the role default ran; `selected_model_id` and `selection_fallback_reason` say why).
These fields are additive. `analysis.song` jobs also carry `model_plan` (per-stage `source`, `selected_model_id`, `fallback_reason`, plus `resolved_at`), fixed at acceptance (#109). The queue retains at most 256 records,
evicts only finished records and returns 429 when all slots are live. There is one inference
worker by default; the HTTP event loop is separate from synchronous adapter execution.

## Adapter extension

Register trusted `ModelAdapter` objects using `create_app(root, token, adapters=[...])`.
Each supplies `ModelInfo`, `validate_options` and synchronous `analyze(context, options)`.
The registry rejects duplicate IDs and mismatched roles. On-disk package discovery/selection
is Issue #17: see [Model Plugins](model_plugins.md).

The default registry adds `SongAdapter(registry)` after individual adapters. Custom adapter
lists stay explicit and are not automatically filled with production models or mock stages.

Adapters call `context.checkpoint()` between inference chunks and report progress using
`context.report()`. The cancellation event is thread-safe. Cancelling a task does not pretend
to stop arbitrary native model code: uncooperative/hung code ultimately requires terminating
the child. No unfinished artifact is advertised as a completed result.

## Artifacts

Core supplies one artifact root. Inputs are normalized relative paths below it; parent
traversal, absolute paths, Windows drives/ADS, backslashes and symlinks are rejected on all OSes.
Results live below `jobs/<service-instance>/<private-job-id>/`. Adapters use `write_json` for
atomic, deterministic JSON publication. Failed/cancelled job directories are cleaned before
terminal completion is exposed. The Core receives relative references only. A completed song
bundle export is not a SongStore registration; its destination fields describe future copies.

Adapters are trusted executable code, not a sandbox. The artifact directory must be private
to the OS account. Checks do not provide protection against a hostile same-user process
racing filesystem replacements. A hard process crash may leave an unreferenced job directory;
job results are not recovered or automatically replayed, and stale-directory GC is deferred.

## Process recovery and persistence

Core checks child exit/health every 500 ms. Three failed health checks trigger recovery;
an observed exit does so immediately. Restart attempts are capped at three for the Core
lifetime with increasing backoff. A stopped/exhausted service makes new analysis unavailable.
Each job pins one child instance: interrupted jobs become `failed`; only new jobs use a new
instance. This prevents duplicate work or accidental association with a recycled private ID.

On normal Core shutdown, Python stops admission, signals cancellation and drains workers.
After the grace period Core kills and reaps the child. `kill_on_drop` also guards early-return
paths. Job records are in-memory and do not survive process restart. An individual Core
analysis job has a one-hour execution deadline; model-specific budgeting is future work.

## Validation

```powershell
python -m pytest python/tests -q
cargo test --locked --workspace --all-targets
cargo test --locked --test job_api -- --ignored
cargo test --locked --test song_bundle_contract -- --ignored
./scripts/check.ps1
```

The explicitly invoked integration test starts the real Python child from Rust, exercises
Core health/models and mock jobs, checks cancellation and structured failure, kills the
owned child, verifies automatic recovery without replay, executes a new job and shuts down.
Python tests cover authentication, structured validation, path rejection, adapter replacement,
queue limits, deterministic artifacts, cleanup, subprocess startup and graceful shutdown.

Full-song tests cover stage failure/cancellation, shared snapshot integrity, existing downstream
algorithms on synthetic audio and Python/Rust document compatibility. They do not establish
real-singing accuracy, atomic production registration or a finished karaoke player.

## Build corrections carried with this issue

The earlier Windows CI reported success despite Rust compilation errors because native
command exit codes were not propagated by `check.ps1`. Checks now stop on nonzero exits and
Python tests actually run. The malformed newline byte literal in SongStore is repaired;
formatting and Clippy findings are corrected rather than suppressing the lint gate.

## Primary implementation references

- FastAPI lifespan: https://fastapi.tiangolo.com/advanced/events/
- Tokio child lifecycle: https://docs.rs/tokio/latest/tokio/process/struct.Child.html
- Reqwest client: https://docs.rs/reqwest/latest/reqwest/struct.ClientBuilder.html
- PowerShell native exit handling: https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_preference_variables

## Playback-priority deferral (Issue #43, slices 43.2 / 43.4)

- A heavy job (`analysis.*` except `analysis.mock`: stems, lyrics, alignment, pitch, events,
  notes, song) created while the karaoke session is `playing` stays `queued` with
  `stage: "deferred"` and `deferred_reason: "playback_active"` (the field is omitted otherwise).
  It starts when the session leaves `playing` (paused/stopped/finished/interrupted all count as
  not playing). Running jobs are never interrupted.
- `POST /jobs/{id}/cancel` ends a deferred job as `cancelled`. Waiting is bounded
  (default 30 minutes); past the limit the job becomes `failed` with `deferred_timeout`.
- `AppState::with_defer_while_playing(false)` disables the policy (default on);
  `with_defer_max_wait` sets the limit. The policy is held in memory, not persisted.
- Resource policy (#43 43.3, defaults keep current behaviour): `OPEN_KARAOKE_MAX_HEAVY_JOBS`
  (`unlimited` or integer >= 1; `AppState::with_max_concurrent_heavy_jobs`) holds extra heavy jobs
  `queued` with `deferred_reason: "heavy_job_limit"` (cancellable; the playback wait and this wait share one
  deadline, so the total start delay stays within `defer_max_wait`).
  `OPEN_KARAOKE_WORKER_PRIORITY` (`inherit`/`below_normal`/`idle`) sets the Python worker priority
  class at spawn on Windows only (other platforms warn and use `inherit`). Invalid values stop Core
  at startup. Effect on underruns is Unverified until 43.5/H real-device comparison.
- Job failure, cancellation and worker crash never change the karaoke session; the Job table and
  the session are independent. Core only reads the session state (read-only).
- CI proves this contract only (`core` unit tests, `job_api` tests). Real-device underrun and
  p95 behaviour under load remains Unverified (see audio_engine.md, 43.1/43.5).
