from dataclasses import dataclass

from utils.enums import Mode


@dataclass
class RecorderConfig:
    mode: Mode
    url: str | None = None
    user: str | None = None
    room_id: str | None = None
    automatic_interval: int = 5
    cookies: dict | None = None
    proxy: str | None = None
    output: str | None = None
    duration: int | None = None
    use_telegram: bool = False
    bitrate: str | None = None
    ffmpeg_path: str | None = None
    use_tikrec: bool = True
    # Humanised pacing / browser identity. All defaults are conservative and
    # additive: they never require new CLI arguments or bypass a rate limit.
    fingerprint_profile: str = "chrome136"
    locale: str = "en-US"
    http2_enabled: bool = True
    tls_version: str = "auto"
    request_timeout_s: int = 15
    min_request_gap_ms: int = 500
    gap_jitter_ms: int = 700
    jitter_profile: str = "lognormal"
    jitter_cv: float = 0.35
    jitter_min_s: float = 3.0
    jitter_max_s: float = 25.0
    phase_spread: bool = True
    scheduler_tick_s: int = 10
    respect_retry_after: bool = True
    adaptive_enabled: bool = True
    max_detect_delay_s: int = 120
    human_window_enabled: bool = False
    # Shared objects may be supplied by the caller; no CLI flags are required.
    profile: object | None = None
    pacing: object | None = None
