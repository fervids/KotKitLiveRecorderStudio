# Wave 2 Performance Verification — Before / After (Agent 4)

**Date:** 2026-11-28
**Repo:** `C:\Users\sales\Documents\jargon`
**Scope:** Investigation-only verification. No source file was created, modified, deleted, moved, or copied. No live DB, recordings, cookies, or network services were touched.

## 1. Method (kept identical to Wave 1 unless noted)

- Python: `C:\Users\sales\Documents\jargon\.venv\Scripts\python.exe` (3.11.9).
- `PYTHONDONTWRITEBYTECODE=1`.
- Required env vars set for every process:
  - `TIKTOK_RECORDER_LOG_FILE=0`
  - `TIKTOK_RECORDER_DATA_DIR=C:\Users\sales\AppData\Local\Temp\opencode` (pre-existing temp dir)
- Isolation patches applied **before** importing app modules:
  - `sqlite3.connect` → `:memory:` (live `gui_state.sqlite3` never opened).
  - `logging.handlers.RotatingFileHandler` → no-op `logging.Handler` subclass. Wave 1 used a lambda; the current `logger_manager.py` defines `class SafeRotatingFileHandler(RotatingFileHandler)`, so a lambda is no longer a legal base class. The class patch preserves the intent; file logging is also disabled by the env var.
  - `Path.read_text` stubbed for `cookies*.json`. With the data-dir override, cookie paths already resolve into the temp dir; the stub was retained for parity.
- Synthetic in-memory FLV streams and synthetic account/stat payloads; `time.perf_counter()` timing.
- Cold import caveat: Wave 1's 3502 ms "cold" run was a genuinely fresh process. Wave 2's first run (721.6 ms) followed other imports in the same session, so it is **not** a comparable cold-cache measurement. Only warm comparisons are used below.

## 2. Before / after table

| ID | Metric | Baseline (Wave 1) | Current (Wave 2) | Delta | Verdict / notes |
|---|---|---|---|---|---|
| **M1** | Import `gui.webapp.launcher` total | 3502 ms cold; **819 ms warm** | 721.6 ms first run; **490.5 ms / 452.0 ms warm**; importtime cumulative 451.98 ms | Warm **−40…−45 %**. Cold not comparable (cache state differed). | **Landed:** lazy `requests` import in `utils/notifier.py` and `gui/webapp/stream.py`. Importtime tree now contains **no `requests`** module (baseline cumulative 390 ms). New cumulative leaders: `http.server` 133 ms, `logging` 95 ms, `sqlite3` 67 ms. |
| **M2** | FLV normalizer, 9.96 MB / 10 000 tags | 16 KB 36.9 MB/s; **64 KB 327.8 ms, 30.4 MB/s, 32.8 µs/tag**; 256 KB 26.9 MB/s | 16 KB 48.4 MB/s; **64 KB 278.8 ms, 35.7 MB/s, 27.88 µs/tag**; 256 KB 37.8 MB/s | ~15–30 % faster in this run | **No equivalence regression:** output SHA-256 equals input (`bbd4079b601042ba…`), 10 000 tags, 0 splices, exact byte count 10 440 013. Reconnect case: 448.5 ms → **170.0 ms**, still 1 splice / 1 reconnect, same 13-byte trailing-header drop. Improvement likely partly run variance: reconnect scan path was **not** changed. |
| **M4** | Declared-huge FLV tag delivered in 64 KB pieces | 1 MB 13.8 ms; 5 MB 213 ms; 10 MB **838 ms** (per feed 813/2634/5207 µs) | 1 MB 14.8 ms; 5 MB 261.7 ms; 8 MB 553.6 ms; **9 MB 6214 ms; 10 MB 8882 ms** (per feed 869/3231/4292/42 857/55 168 µs) | **Severe regression above the cap:** 10 MB 838 ms → 8.88 s (~10.6× slower). ≤8 MiB essentially unchanged/slightly slower. | **Regression from the 8 MiB cap** (`recorder_service.py:96,259-265`): an oversized declared size is dropped one byte at a time, so `_find_reconnect_header()` rescans the whole growing buffer and `del buffer[:1]` memmoves it — O(n²). Final buffer collapses to 10 bytes. Typical TikTok tags are a few KiB, so production impact is likely small, but the pathological case is now much worse. |
| **M7** | `AppState.save()` / in-memory SQLite, full payload | 9 accts 40.1 ms; 50 accts 228 ms; 200 accts **923 ms** | 9 accts **22.58 ms**; 50 accts **88.69 ms**; 200 accts **344.32 ms** (repeat 340–425 ms) | ~44–61 % faster | **Measured improvement, but full-state rewrite is still present** (`DELETE FROM` + `executemany INSERT` for all tables, 2.71 MB payload at 200 accounts). Absolute cost remains high. Cause not clearly attributable to a documented optimization; `state.py:934-944` now holds `self.lock` across `_payload()` **and** `storage.save()`, which may increase lock contention under concurrency (not measured here). |
| **M7 supp.** | `stats_public()` / payload size | 1.21 / 18.84 / 46.62 ms; 140 / 692 / 2710 KB | 2.05 / 10.04 / 44.54 ms; 140 / 692 / 2710 KB | Mixed, no clear trend | Payload sizes unchanged — **stats SSE payload reduction deferred**. |
| **M8** | SSE broadcast ×1000, 1 subscriber | **49.5 µs/event**, queue capped at 500 | **14.0 µs/event** with full stats payload; 7.3–7.7 µs with small payload (repeat) | Direction favorable; high variance | Queue still caps at 500 and still silently drops later events. Broadcast code itself was not listed as changed; treat magnitude as noisy. |
| **M12** | `RequestPacer.record_outcome` ×20 000 | **23.8 µs/call** | **7.0 µs** first run; 3.7–3.8 µs repeat | **3–6× faster** | **Landed:** p95 decision now uses an O(1) running slow-latency counter instead of sorting 200 floats per response (`pacing.py:46-56,511-534`). |
| **M12** | `RequestPacer.next_gap` ×20 000 | **3.15 µs/call** | 18.85 µs first run; 6.3–8.0 µs repeat | Appears slower, **inconclusive** | Large run-to-run variance; `next_gap` code path is unchanged. Do not claim a regression or improvement. |
| **M12** | `request_metrics.record_outcome` ×20 000 | **0.79 µs/call** | 10.99 µs first run; 4.5–4.9 µs repeat | Appears slower, **inconclusive** | Now delegates AIMD to `pacing.RequestPacer(penalty_per_response=True)` (`request_metrics.py:34,112`); still single-digit µs in repeat runs. |
| **M12** | AIMD politeness sequence (24 deterministic steps) | Old algorithm (sort-based p95) | 14 state mismatches; final adaptive **1.55** vs old **1.475** | **Behavioral difference, not bit-identical** | New code resets `clean_streak` on slow-p95 entry (`penalise` branch) where old code did not, so recovery is slower. Direction is **more conservative** (higher adaptive factor longer), not less polite. `cooldown_remaining` (30.0), `rate_limit_hits` (1), and legacy metrics slow penalty (1.50, expected 1.50) match. |
| **M13** | Full test suite | 288 tests, **72.821 s**, OK; repeated `PermissionError` rollover traces; many `--- Logging error ---` | **399 tests**, **102.735 s** internal (108.56 s wall), **OK**; `PermissionError` count **0**, `Logging error` count **0** | Runtime not comparable (111 more tests); reliability issue resolved | **Landed:** PID-scoped log filename + `SafeRotatingFileHandler` + `TIKTOK_RECORDER_LOG_FILE=0`. (A literal `FAILED` substring in captured output came from the log line "Failed to close HTTP client", not a test result.) |

## 3. Landed vs deferred

**Landed and supported by measurements**
- Lazy `requests` import in `notifier.py` / `stream.py` → M1 warm startup ~819 ms → ~452–490 ms; `requests` absent from import tree.
- Pacer no longer sorts 200 latencies per response → M12 `record_outcome` 23.8 µs → 3.7–7.0 µs.
- PID-scoped / defensive log rotation → M13 zero permission/logging errors vs baseline's repeated failures.
- 8 MiB FLV tag-size cap → present (M4), but see regression below.
- State save path refactor → M7 faster (923 → 344 ms at 200 accounts), though the full rewrite remains.

**Deferred / unchanged (per change list and measurements)**
- Full-state SQLite rewrite: still `DELETE` + `INSERT` of every settings/account/stat/session row; M7 payload 2.71 MB at 200 accounts and ~344 ms in memory remain.
- Stats SSE payload size: unchanged (140/692/2710 KB); no dedicated M9 re-run was requested.
- Keyed DOM reconciliation / frontend: not measured in this wave.
- FLV buffer write path and reconnect-header scan cursor: unchanged. The ≤8 MiB partial-tag case is still quadratic (M4 5 MB 261.7 ms → 8 MB 553.6 ms).
- `default_timeout` wiring and bounded heavy-job executor: landed in source but not isolated by the requested benchmark set.

## 4. Regressions and honest caveats

1. **M4 oversized-tag regression (confirmed):** for declared tag sizes >8 MiB, current code is ~10× slower than baseline at 10 MB (8.88 s vs 0.838 s) because the cap triggers one-byte-at-a-time drops with a full-buffer rescan/memmove on every 64 KB chunk. No timestamp/splice change was observed in the normal or reconnect streams, but a malformed/oversized tag can now stall the recorder thread for seconds.
2. **M12 AIMD not bit-identical (confirmed):** new pacer is more conservative after slow-p95 events (final adaptive 1.55 vs 1.475). No safety degradation found; do not describe this as "unchanged".
3. **M12 `next_gap` / metrics timing (inconclusive):** measured slower than baseline in this environment, but repeat runs varied 2–3×; no code change in those paths was reported.
4. **M7 lock scope:** `AppState.save()` now holds `STATE.lock` across the SQLite write. Single-thread timings improved; concurrent contention may be worse and was not measured.
5. **M1 cold comparison unavailable:** only the warm comparison is valid; the first current run was not a true cold-cache measurement.
6. **M13 runtime comparison invalid:** 399 vs 288 tests; the meaningful result is OK plus zero rollover errors.

## 5. Key numbers for the orchestrator

- Warm startup: **819 ms → 452–490 ms**; `requests` import eliminated.
- Normalizer (64 KB chunks): **30.4 → 35.7 MB/s**, output byte-for-byte identical (SHA-256 match).
- Full-state save (200 accounts, in-memory): **923 ms → 344 ms**, but still a full rewrite.
- Pacer `record_outcome`: **23.8 µs → 3.7–7.0 µs**.
- Declared 10 MB malformed tag: **838 ms → 8.88 s (regression)**.
- Test suite: **399 tests OK in 102.7 s**, **0** log-rollover errors.
