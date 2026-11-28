"""Report failures at the device boundary to the interaction runtime."""
class AudioHostError(RuntimeError):
    """The audio device failed to accept or deliver its current stream."""
