# Consolidated Audit Issue List — TikTok Live Recorder — Studio v7.7.1

Baseline: Python 3.11.9, 288 tests passing (~73 s), wheel/sdist stale.
Sources: 10 independent agent investigations (architecture, recording, streaming,
performance, backend/HTTP, frontend, SQLite, security, QA, release).

Severity: **Critical** = data loss / security exposure / recording corruption / major crash.
**High** = major functionality or reliability failure. **Medium** = performance,
inconsistency, maintainability. **Low** = polish.

---

## Critical

| ID | Issue | Root cause | Affected | Fix (assigned) | Risk | Verification |
|---|---|---|---|---|---|---|
| C1 | Shipped wheel/sdist omit 4 imported modules; installed entry point cannot start | Artifacts built from stale tree; no build verification | `dist/*`, `src/tiktok_live_recorder.egg-info/SOURCES.txt` | Rebuild from clean tree, add import smoke test (orchestrator, final integration) | Low | `zipfile -l` diff vs source; clean-venv install + import |
| C2 | Installed mode writes DB/cookies into Python's `Lib` | `ROOT = Path(__file__).parents[3]` only valid in source checkout | `state.py:69-75`, `storage.py:75-76` | `paths.py` app-data dir (A7) | Medium | Installed wheel launch from other cwd |
| C3 | Any `DatabaseError` (incl. transient lock) deletes/quarantines the user DB | Overbroad catch + `_discard_file()` unlink | `storage.py:298-315,416-427` | Narrow corruption detection, quarantine copy (A7) | Low | Temp DB: locked/read-only/schema/garbage cases |
| C4 | Failed load + subsequent save silently wipes real state | `load()` returns empty defaults; `save()` full-table replace | `storage.py:176-280`, `state.py:663-669` | Load-failure guard + lock snapshot/write (A7) | Low | Lock during load then save; rows preserved |
| C5 | Malformed legacy `gui_state.json` bricks startup permanently | No shape validation; poison committed before per-account conversion | `state.py:569-635` | Validate before save; skip bad rows; migration marker (A7) | Low | Parameterized malformed JSON tests |
| C6 | Unauthenticated GET returns full TikTok session cookies | GET has no `_guard()`; returns raw cookie values | `server.py:628-647`, `state.py:289-318` | Metadata-only GET + guarded reveal POST (A8/A6/A7) | Medium | Endpoint tests with hostile Origin/Host |
| C7 | Wildcard CORS on SSE/streams leaks signed CDN URLs and activity to any webpage | `Access-Control-Allow-Origin: *` on all chunked responses | `server.py:343-352`; `state.py:708,1088` | Restrict origins, redact broadcasts (A8/A7) | Low | Cross-origin EventSource/fetch tests |

## High

| ID | Issue | Root cause | Affected | Fix (assigned) | Risk | Verification |
|---|---|---|---|---|---|---|
| H1 | Disk-space protection never fires mid-stream | Check outside chunk loop | `recorder_service.py:690-707` | Move inside loop, keep throttle (A2) | Low | Synthetic 50-chunk stream |
| H2 | Failed conversion leaves partial `.mp4` reported as completed | Partial output never removed; UI globs `*.mp4` | `recorder_service.py:1006-1016`, `state.py:1805-1814` | Delete partial output on failure (A2) | Low | Fake ffmpeg failure test |
| H3 | Fatal stream error leaves `_flv.mp4` listed as completed | Early return skips cleanup | `recorder_service.py:791-803` | Rename to `.flv` (A2) | Low | Fake stream error test |
| H4 | CLI duration re-arms on every CDN rotation | `start_time` inside CDN loop | `tiktok_recorder.py:319-320` | Hoist above loop (A2) | Low | 2-CDN synthetic test |
| H5 | Malformed FLV tag size stalls normalizer forever | Only tag type validated, not size | `recorder_service.py:208-221` | Size ceiling + resync (A2) | Medium | Malformed tag fixture |
| H6 | Stall timeout never triggers on trickling stream | Check outside chunk loop | `recorder_service.py:738-746` | Check inside loop (A2) | Low | Slow-chunk fake stream |
| H7 | Wrong-shaped tables cause silent permanent persistence failure | `CREATE TABLE IF NOT EXISTS` no validation | `storage.py:317-325` | Schema validation + self-heal (A7) | Low | Wrong-shape temp DB tests |
| H8 | Retention can delete active recordings and unrelated sidecars | mtime-only, no job check, unconditional sidecar unlink | `state.py:126-132,1870-1887` | Age from sidecar, skip active jobs, validate sidecars (A7) | Low | Fake running job + unrelated files |
| H9 | Cookie profile update/delete unsynchronized, non-atomic | Only add() locks; truncate-in-place writes | `state.py:372-438` | Lock all CRUD, atomic replace (A7) | Low | Concurrent index ops |
| H10 | Stale snapshot overwrite loses updates | Payload built before storage lock | `state.py:663-669` | Lock around snapshot+write (A7) | Low | Barrier race test |
| H11 | Unbounded background jobs / 30-min blocking handler | Thread per request, no cap/single-flight | `server.py:776-796`, `video_editor.py:498-563` | Bounded executor, single-flight, 202 status (A8/A3) | Medium | N concurrent requests |
| H12 | No HTTP read timeout; slowloris pins threads | No `Handler.timeout`, queue size 5 | `server.py:251-254,1250-1271` | Timeout + larger backlog (A8) | Low | Partial-header socket test |
| H13 | Account removal can orphan a newly started recording | `job.stop()` outside lock | `state.py:923-935,1342-1408` | Hold lock for full remove (A7) | Low | Interleaved test |
| H14 | No Host-header validation enables DNS rebinding | Host never checked; GET unauthenticated | `server.py:278-330` | Validate Host/Origin on all methods (A8) | Low | Spoofed Host test |
| H15 | SSRF via HLS asset proxy and webhook URL | Substring host match, redirects followed, no URL validation | `stream.py:55-60`, `notifier.py:15-25` | Exact host suffix, https, DNS checks, validator (A3/A8) | Medium | Lookalike host tests |
| H16 | Secrets in logs/settings API/backups | Raw proxy URLs, webhook tokens, full settings | `http_client.py:237-253`, `state.py:637-676` | Redaction (A3/A7) | Low | Grep secrets in outputs |
| H17 | HLS hero retries forever; tiles have unbounded back buffer | No retry cap; default `backBufferLength: Infinity` | `app.js:339-363,842` | Retry cap + shared config (A6) | Low | Mocked fatal errors |
| H18 | Startup imports `requests` (~390 ms warm / ~1.9 s cold) | Module-level imports in notifier/stream | `notifier.py:8-10`, `stream.py:17`, `state.py:22` | Lazy import proxy (A3) | Low | `-X importtime` before/after |
| H19 | Full-state SQLite rewrite on every save | No dirty tracking; DELETE+INSERT all tables | `state.py:637-669`, `storage.py:187-280` | Lock fix now; debounce/incremental deferred (A7) | Medium | 50-account save timing |
| H20 | Full stats SSE broadcast per check | `stats_public()` arrays serialized per event | `state.py:1544-1575,1088-1108`, `server.py:1081-1103` | Deferred lightweight summary (remaining) | Medium | Bytes/event measurement |
| H21 | Frontend rebuilds large DOM trees per SSE event | Full innerHTML re-renders | `app.js:2780-2854,916-974,2581-2593` | Page gating (A6); keyed updates deferred | Medium | DOM mutation profile |
| H22 | Log rollover PermissionError (44 in baseline) | Windows rename fails if another process holds log | `logger_manager.py:9-14,69-83` | PID-scoped filename + fallback (A10) | Low | Two-process log test |
| H23 | Username path traversal in GUI recording output | No sanitization in GUI path | `recorder_service.py:442-456`, `live_info.py:141-175` | Shared sanitizer (A2/A7) | Low | Crafted username test |

## Medium

- M1 Range gaps: multi-range/HEAD+Range/HEAD error body/TOCTOU (`server.py:382-462`) — A8.
- M2 Legacy ffmpeg pipelines diverged; `str.replace("_flv.mp4")` path bug (`video_management.py:66`) — A2.
- M3 Import-time singleton starts watcher + opens DB (`state.py:1942`) — A7.
- M4 `stats` samples not persisted until unrelated save — A7 (throttled flush).
- M5 Backup non-atomic, no validation; no restore — A7/A8.
- M6 Schema version 99 read as v1 and downgraded — A7.
- M7 Proxy probe thundering herd; `timeout=None` — A3.
- M8 Trim timeout bypass on silent ffmpeg — A3.
- M9 Sidecar symlinks/hardlinks read/delete without re-resolve — A8.
- M10 SSE queue silently drops at 500; no subscriber cap — A7/A8.
- M11 HLS asset proxy has no cancellation — A3/A8.
- M12 FLV tiles lack latency-chasing config; high HLS latency — A6.
- M13 Frontend: strip not rebuilt, shortcuts hijack focused buttons, low contrast, RAF churn, thumbnail full-table rebuild, hidden-page SSE renders, `/` shortcut, stale cookie form — A6.
- M14 README drift (WebView2, 107 tests, CLI claims) — A10.
- M15 run.bat error propagation / venv validation — A10.
- M16 Launcher no-browser hang, missing `server_close()` — A10.
- M17 Per-check API clients not explicitly closed — deferred.
- M18 `recordings()` rescans/reopens every MP4 — deferred.
- M19 Pacer/metrics duplicate AIMD and inert `request_timeout_s` — A1.

## Low

- Unused CSS/JS, a11y labels/ARIA, toast flood, stale-response tokens, dead code,
  `.gitignore` gaps, dependency upper bounds, per-response p95 sort — A1/A6/A10.

## Explicitly deferred (documented, not fixed in this pass)

- Full split of `state.py`/`server.py` god modules behind facades (high risk, no functional gain).
- Incremental SQLite schema (append-only samples table) and debounced saves (durability trade-off).
- Lightweight stats SSE summary (requires frontend chart review).
- Keyed incremental DOM reconciliation for all pages (larger change; page gating applied).
- Recorder scan cursor + write-buffer changes touching timestamp-critical code (A2 may apply cursor only after full regression).
- Restore endpoint for backups and OS credential storage for secrets (architecture change).
- Removing `distro`/`ffmpeg-python` dependencies and making Telegram optional (compatibility risk).

---

## Change management

- File ownership was assigned per workstream to avoid conflicting edits:
  A1 `tiktok_api/pacing/metrics/utils` · A2 recorder pipeline · A3 stream/editor/notifier/http_client ·
  A6 frontend assets · A7 state/storage/paths · A8 server/HTTP · A10 release/docs/logger.
- Wave 2 (after implementation): A4 before/after performance measurements, A5 concurrency
  review + regression tests, A9 full-suite verification + consolidated regression tests.
- Orchestrator performs final integration, build verification and report.
