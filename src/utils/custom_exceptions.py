class TikTokRecorderError(Exception):
    """Base exception for all TikTok Recorder errors."""

    def __init__(self, message):
        super().__init__(message)


class UserLiveError(TikTokRecorderError):
    """Error related to user live status."""

    def __init__(self, message):
        super().__init__(message)


class LiveNotFound(TikTokRecorderError):
    """Raised when a live stream is not found."""

    pass


class ArgsParseError(TikTokRecorderError):
    """Raised for argument parsing errors."""

    pass


class TikRecUnavailableError(TikTokRecorderError):
    """Raised when the tikrec signing service is unreachable or returns an unexpected response."""

    pass
