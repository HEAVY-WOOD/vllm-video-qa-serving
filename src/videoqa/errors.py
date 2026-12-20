"""Application errors for the gateway layer."""


class VideoValidationError(ValueError):
    """The uploaded object violates a gateway validation rule."""


class VideoProbeError(RuntimeError):
    """ffprobe could not extract valid video metadata."""
