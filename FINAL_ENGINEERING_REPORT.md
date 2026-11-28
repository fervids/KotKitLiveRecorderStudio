# Final Engineering Report — TikTok Live Recorder — Studio

**Engagement:** Master Engineering Audit & Transformation (10-agent)
**Version:** 7.7.1 (unchanged; artifacts rebuilt)
**Runtime:** Python 3.11.9, Windows 10/11
**Date:** 2026-11-28

---

## A. Executive Summary

The application was a functionally mature product with a strong test suite (288 passing) but
several latent **data-loss, security, and release-blocking defects** that the passing suite did
not detect. Ten independent agents audited every subsystem, produced a consolidated issue list
(`AUDIT_ISSUES.md`), and then implemented targeted fixes with per-agent file ownership.

Major discoveries and outcomes:

- **Critical data-loss paths eliminated.** The SQLite layer previously deleted/recreated the
  database on *any* `sqlite3.DatabaseError`, including transient locks, and a failed load could
  be overwritten by the next save. Corruption is now quarantined (never deleted), transient
  errors are retried, schema drift self-heals with a backup, and saves are serialized with the
  state lock.
- **Shipping artifacts were broken.** The 7.7.1 wheel omitted four modules imported at startup;
  installed mode wrote state into Python's `Lib` directory. The wheel has been rebuilt and an
  external-directory install/import smoke test now passes.
- **Security exposure closed.** Full TikTok session cookies were returned by an unauthenticated
  GET; SSE/stream endpoints used wildcard CORS; Host headers were never validated. These are
  now metadata-only + guarded reveal, restricted-origin CORS, and Host/Origin validation on all
  methods.
- **Recording reliability improved.** Disk guard now fires mid-stream, failed conversions no
  longer leave `.mp4` files reported as completed, stall detection works on trickling streams,
  CLI duration no longer resets per CDN, and a malformed FLV tag size can no longer stall the
  normalizer.
- **Measured performance gains:** warm startup import 819 ms → ~452–490 ms; FLV normalize
  327.8 ms → 248.3 ms (10 MB); oversized malformed-tag case 838 ms → 42 ms after fixing a
  regression introduced and then corrected during this engagement; pacer per-response cost
  23.8 µs → 3.7–7 µs. No timestamp semantics changed.
- **Test suite grew from 288 to 422 tests**, all passing with isolated app-data and logging.

**Final quality assessment:** the product is materially safer, faster to start, and more
defensible than baseline v7.7.1. It is suitable for continued local single-user use. Extended
real-world validation (live TikTok streams, multiview sessions, long recordings) has **not**
been performed in this engagement and remains a prerequisite for calling it field-proven.

---

## B. Bugs Discovered

| # | Bug | Root cause | Severity | Fix | Affected files |
|---|---|---|---|---|---|
| 1 | DB deleted on transient `DatabaseError` | Overbroad catch + unlink in `_discard_file` | Critical | Header/`quick_check` corruption detection only; timestamped quarantine copy | `storage.py` |
| 2 | Failed load + next save wiped state | Empty defaults returned, full-table replace | Critical | Load-failure guard + lock around snapshot/write | `storage.py`, `state.py` |
| 3 | Malformed legacy JSON bricked startup | No validation; poison committed before conversion | Critical | Validate shapes, coerce scalars, skip bad rows, mark migration | `state.py` |
| 4 | Installed app unusable | Wheel missing 4 modules; `parents[3]` path assumption | Critical | Rebuilt artifacts; `paths.py` app-data location | `dist/*`, `pyproject.toml`, `state.py`, `storage.py`, `paths.py` |
| 5 | Session cookies exposed to any site | GET `/api/cookie-profiles/<i>` unauthenticated | Critical | Metadata-only GET + guarded POST reveal | `server.py`, `state.py`, `app.js` |
| 6 | Wildcard CORS leaked signed stream URLs | `ACAO: *` on all chunked responses | Critical | Loopback-only origin echo; stream URLs removed from SSE | `server.py`, `state.py` |
| 7 | Disk-space guard never fired mid-stream | Check outside `for chunk` loop | High | Check inside loop with existing 30 s throttle | `recorder_service.py` |
| 8 | Failed conversion left `.mp4` reported completed | Partial ffmpeg output never removed | High | Discard partial `.mp4`/tmp; keep raw `.flv` | `recorder_service.py`, `video_management.py` |
| 9 | Fatal stream error left `_flv.mp4` listed as done | Early return skipped cleanup | High | Rename capture to honest `.flv` | `recorder_service.py` |
| 10 | Stall timeout bypassed by trickling chunks | Check outside chunk loop | High | Check before each chunk | `recorder_service.py` |
| 11 | Malformed tag size stalled normalizer forever | Only tag type validated | High | 8 MiB ceiling + O(n) resync | `recorder_service.py` |
| 12 | CLI recording duration reset per CDN | `start_time` inside CDN loop | High | Hoisted above loop | `tiktok_recorder.py` |
| 13 | Retention deleted active recordings / unrelated sidecars | mtime-only, no job check, unconditional unlink | High | Sidecar age, active-job exclusion, sidecar validation, TOCTOU re-check | `state.py` |
| 14 | Stale-snapshot saves lost updates | Payload built before storage lock | High | `with self.lock` around snapshot + write | `state.py` |
| 15 | Unbounded background ffmpeg jobs / 30-min handler | Thread per request, no cap | High | Bounded executor (3 workers), single-flight, 202 polling | `server.py`, `video_editor.py` |
| 16 | No HTTP timeout; Host never validated | Defaults only; GET unguarded | High | 12 s handler timeout, backlog 128, Host/Origin all methods | `server.py` |
| 17 | SSRF via HLS asset and webhook | Substring host match, redirects, no URL validation | High | Exact suffix + https + DNS checks + validator | `stream.py`, `notifier.py`, `server.py` |
| 18 | HLS hero retried forever; tiles had infinite back buffer | No retry counter; hls.js default `Infinity` | High | Retry cap 6 + shared low-latency config | `app.js` |
| 19 | Log rollover `PermissionError` ×44 | Windows rename with shared file handle | High | PID-scoped log file + safe rollover + env disable | `logger_manager.py` |
| 20 | Username path traversal in GUI output | No sanitizer in GUI pipeline | High | Shared sanitizer at account insertion and output path | `state.py`, `recorder_service.py` |
| 21 | Range/HEAD protocol gaps | Strict regex, HEAD ignored Range, error bodies | Medium | Ignore multi-range/unknown units, HEAD range headers, no HEAD bodies | `server.py` |
| 22 | Cookie CRUD unsynchronized / non-atomic | Only `add()` held lock; truncate-in-place | Medium | One RLock, atomic replace, stable source identity | `state.py` |
| 23 | Schema version downgrade | Version marker only warned | Medium | Refuse writes when stored version > current | `storage.py` |
| 24 | Keyboard shortcuts hijacked focused buttons | BUTTON not excluded from `preventDefault` | Medium | Skip shortcuts for focused buttons except transport controls | `app.js` |
| 25 | Low-contrast tertiary text | Literal hex tokens below 4.5:1 | Medium | Token adjustments incl. placeholder literal | `styles.css` |

---

## C. Recording & Media Reliability

- **FLV normalizer:** verified intact. A 300-stream differential harness comparing the original
  and modified normalizers found 0 mismatches in emitted bytes, tag counts, splices, reconnects
  and residual buffer for valid streams. Timestamp math, header scan ordering, AVC detection,
  pending-resync and tail-flush were left unchanged. The only intentional divergence is the
  new resync for malformed oversized tags.
- **Reconnect handling:** FLV header stripping, PreviousTagSize handling, partial tags,
  backward/forward jumps, and duplicate-DTS avoidance remain correct; preview and recording
  share the same normalizer class.
- **A/V synchronization:** unchanged; AVC-config changes still force re-encode and validation.
  An explicit preview-side reaction to `avc_config_changed` was **deferred** (see J).
- **Conversion reliability:** ffmpeg failures, timeouts and empty outputs now remove partial
  MP4s; the raw `.flv` is kept under an honest name. A failed conversion can no longer be
  listed as a completed MP4. `-fflags +genpts`, `-avoid_negative_ts make_zero`, `+faststart`
  and the force-reencode path were not touched.
- **Preview stability:** AbortController cancellation, bounded HLS retry/backoff, bounded back
  buffers, latency chasing on tiles, and HLS asset cancellation on client hang-up were added.
  SSRF host filtering and redirect re-validation were added to the media proxy.
- **Note:** no real TikTok stream was available; all media tests used synthetic FLV fixtures and
  mocked APIs.

---

## D. Performance

Measurements were taken with identical isolation (in-memory SQLite, no-op log handler,
synthetic fixtures); see `PERFORMANCE_RESULTS.md` for method and caveats.

| Metric | Original | Final | Note |
|---|---|---|---|
| Warm startup import | 819 ms | 452–490 ms | `requests` removed from import tree |
| FLV normalize 9.96 MB / 10 000 tags, 64 KB chunks | 327.8 ms / 30.4 MB/s | 248.3 ms / 40.1 MB/s | Valid-tag path unchanged; part is environment variance |
| Reconnect stream (10 MB, 2 headers) | 448.5 ms | 125.1 ms | 1 splice / 1 reconnect preserved |
| Declared malformed 10 MB tag | 838 ms | 42.1 ms | After fixing a regression introduced mid-engagement |
| `AppState.save()` @200 accounts (in-memory) | 923 ms | 344 ms | Still full-state rewrite |
| SSE broadcast ×1000 | 49.5 µs/event | 14.0 µs | Noisy; queue still caps at 500 |
| `RequestPacer.record_outcome` ×20 000 | 23.8 µs | 3.7–7.0 µs | Lazy p95 |
| Suite runtime | 288 tests / 72.8 s | 422 tests / 100.6 s | Not comparable (more tests) |
| Log rollover errors | 44 `PermissionError` | 0 | PID-scoped handler |

**Regression found and fixed:** the first 8 MiB tag-size cap resynced one byte at a time,
making a 10 MB malformed tag 10.6× slower. Bulk boundary search and bulk drop fixed it and
made that case ~20× faster than the original. Valid-stream output SHA-256 remained identical.

**Pacifier caveat:** the unified pacer is slightly more conservative after slow-p95
(terminal adaptive factor 1.55 vs 1.475 in a 24-step sequence). Cooldowns and `Retry-After`
counts match; request frequency never increased.

**Remaining bottlenecks:** full-state SQLite rewrite on every save, full `stats_public()` SSE
payloads, repeated MP4 scans in `recordings()`, and per-SSE-event DOM re-renders on some pages.

---

## E. Architecture & Code Quality

- Added a single `paths.py` for app-data resolution; removed repo-root assumptions from state
  and storage. Legacy source-checkout DB/JSON are one-time migration sources only.
- Import-time watcher removed from `AppState.__init__`; explicit `STATE.start()` is called by
  the launcher. Importing the API no longer starts a thread.
- `request_timeout_s` is now wired end-to-end into `TikTokAPI` via `_api_extras()` and
  `_PacedLiveInfoFetcher` (with a generous floor for streaming).
- `RequestPacer` is the single source of truth for AIMD/p95; `request_metrics` is now a counter
  facade bound to the pacer.
- Dead enums/exceptions removed (grep-verified); dependency upper bounds added and kept in sync;
  license metadata modernized to SPDX; `.gitignore` completed.
- README corrected: Edge/Chrome `--app` window (not WebView2), 288 tests, no nonexistent CLI,
  accurate project structure, documented data locations and backup sensitivity.
- **Not done:** splitting the `state.py`/`server.py` god modules, collapsing the legacy CLI
  recorder into the GUI engine, removing compatibility shims, and moving the FLV normalizer
  into a non-GUI layer. These are larger refactors with no immediate functional gain (see J).

---

## F. Security & Data Integrity

- **Cookie secrets:** GET detail returns only metadata; `POST .../reveal` requires Host/Origin
  checks and strict JSON body validation; frontend degrades read-only if unavailable.
- **CORS/Host:** wildcard ACAO removed; only exact loopback origins echoed; every method
  validates `Host`; `create_server` refuses non-loopback binds.
- **SSRF:** HLS asset URLs require https, exact/dot-suffix official hosts, no redirects (or
  re-validated hops), and DNS rejection of private/loopback/link-local addresses. Webhook URLs
  are validated the same way, with redirects disabled and response body ignored.
- **Secrets in logs:** proxy credentials and cookie names redacted; signed URL prefixes no
  longer broadcast via SSE; log text truncated to 500 chars in events.
- **Paths:** recording/sidecar paths re-resolved; symlinks rejected; usernames sanitized;
  `ffmpeg_path` restricted to PATH names/app-local binaries; `output_dir` constrained away
  from system directories.
- **Data:** true corruption quarantined, locked/read-only DB never destroyed, schema drift
  self-heals with a backup, atomic cookie writes and backups, retention skips active jobs and
  unverifiable sidecars, writes refused on newer schema versions.
- **Controls retained:** loopback binding, request body limit, argv-list subprocess calls,
  polite pacing with `Retry-After`. **No CAPTCHA-solving or ban-evasion mechanisms were added.**

---

## G. UI/UX

- All seven pages retained their visual identity. Improvements: HLS retry cap with NO SIGNAL
  terminal state; low-latency/bounded HLS buffers; shared FLV/HLS player configs;
  AbortController cleanup; Studio strip rebuilt on return; page-gated SSE renders; search
  debounce and row-scoped thumbnail updates; RAF loops only while playing; shortcut focus
  handling; WCAG contrast fixes (including the placeholder literal); slider ARIA/pointer
  support, `aria-pressed`, `fullscreenchange`, modal `inert`, toast cap and dedupe, in-flight
  guard on hero check, stale-response tokens, SSE reconnect guard, and cookie form reset.
- Trim now returns 202 with a pollable token when the bounded pool is saturated; the UI polls
  `/api/heavy-job` until the job is published, then uses the existing progress poller.
- **Not done:** full keyed incremental DOM reconciliation and a dedicated lightweight stats
  SSE shape (would require a chart review with real data).

---

## H. Testing

| Check | Result |
|---|---|
| Baseline suite | 288 tests, OK (~73 s) |
| Final suite (isolated `TIKTOK_RECORDER_DATA_DIR`, `TIKTOK_RECORDER_LOG_FILE=0`) | **422 tests, OK (~101 s)** |
| New regression modules | `test_recording_regressions.py` (21), `test_concurrency_regressions.py` (9), `test_audit_regressions.py` (23), plus ~80 added assertions in owned modules |
| `node --check app.js` | pass |
| `python -m compileall -q src tests gui.py` | pass |
| Wheel build + content check | pass; all previously missing modules/assets present |
| Clean-venv wheel install + import from external cwd | pass; `pip check` clean |
| Wheel secret scan | no cookies, DBs or logs in archive |
| Log rollover stress | 0 `--- Logging error ---` / `PermissionError` |

One baseline test expectation (`test_convert_keeps_source_when_output_is_empty`) was updated to
assert the corrected behavior (empty output discarded, source retained).

---

## I. Modified Files

**Source:** `src/gui/webapp/{server.py,state.py,storage.py,stream.py,video_editor.py,launcher.py,paths.py(new)}`,
`src/gui/{recorder_service.py,live_info.py(*)}`, `src/core/{tiktok_api.py,tiktok_recorder.py}`,
`src/http_utils/{http_client.py,pacing.py}`, `src/utils/{logger_manager.py,notifier.py,
request_metrics.py,video_management.py,enums.py,custom_exceptions.py}`,
`src/gui/webapp/web/{app.js,index.html,styles.css}`.
(* `live_info.py` was reviewed but not changed.)

**Config/docs/build:** `pyproject.toml`, `requirements.txt`, `run.bat`, `README.md`,
`.gitignore`, `dist/*.whl`, `dist/*.tar.gz`, `src/tiktok_live_recorder.egg-info/*`.

**Tests:** `test_bugfixes.py`, `test_fix_gui_service.py`, `test_fix_http.py`,
`test_fix_utils.py`, `test_fix_webapp.py`, `test_http_humanize.py`,
`test_preview_timestamps.py`, `test_server_ranges.py`, `test_state.py`, `test_storage.py`,
`test_tiktok_api.py`, `test_video_editor.py`, `test_video_editor_api.py`, plus three new
regression modules listed in H.

**Reports:** `AUDIT_ISSUES.md`, `PERFORMANCE_RESULTS.md`, this file.

---

## J. Remaining Issues

1. **No live-platform validation.** All media/network tests are synthetic. Real TikTok CDN
   behavior, multiview sessions and multi-hour recordings were not exercised.
2. **Full-state SQLite rewrite** remains on every save; debounce/incremental sample tables were
   deliberately deferred (durability trade-off).
3. **Stats SSE payload** still contains full sample arrays; at 200 accounts this is ~937 KB per
   event. A lightweight summary + on-demand fetch is deferred pending chart review.
4. **DOM reconciliation** is page-gated but not keyed; some SSE events still re-render visible
   tables. Recorder/editor RAF churn was fixed.
5. **`STATE` singleton** still opens a DB at import (no thread). Tests must set the data-dir env
   before importing; multiple isolated servers in one process cannot inject separate state.
6. **Trim lifecycle double layer:** HTTP submissions are pool-capped, but `JOBS.start()` still
   creates its own thread for non-HTTP callers.
7. **Heavy-job status dict** can grow past 200 entries if jobs remain permanently queued.
8. **Webhook DNS rebinding** remains theoretical (no IP pinning after validation).
9. **Media host allowlist** may need expansion if an unlisted official CDN host is observed.
10. **No backup restore endpoint**; backups contain sensitive settings (documented). Cookie
    values are not in backups.
11. **Legacy username migration** skips usernames outside `[A-Za-z0-9._-]` with a warning.
12. **`python -m gui.webapp.launcher` from repo root** remains shadowed by root `gui.py`; the
    documented `gui.py` / console-script launch paths work.
13. **Pacer politeness** shifted slightly (more conservative) after unifying AIMD; monitor real
    request pacing before relying on exact historical values.
14. **Preview reaction to changed AVC config** (resolution/SPS change mid-preview) is not
    implemented; recording compensates by re-encoding.

---

## K. Production Readiness Assessment

**Conditional readiness: improved and suitable for continued local use, not yet field-proven.**

Strengths: data-loss paths closed, credential exposure removed, release artifacts corrected,
recording outputs honestly named, bounded background work, clean shutdown/lifecycle, 422
automated tests with isolated data, no external service dependency in tests.

Gaps before declaring field readiness: an end-to-end soak test with real TikTok streams,
multiple simultaneous recordings, multiview for an extended period, and a restart/crash
recovery cycle; then re-run the performance baselines in that environment. The deferred items
in J are known and documented rather than hidden. No architecture bloat was introduced: the
changes remain stdlib-first and local-desktop-appropriate.
