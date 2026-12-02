"""Define failures that a research provider can return to the conversation."""


class ResearchError(RuntimeError):
    """A sanitized message suitable for the dashboard and tool results."""


class ResearchNoEvidence(ResearchError):
    """A completed public lookup with no usable evidence."""
