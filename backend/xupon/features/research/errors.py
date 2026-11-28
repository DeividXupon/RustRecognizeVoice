"""Define failures that a research provider can return to the conversation."""
class ResearchError(RuntimeError):
    """A sanitized message suitable for the dashboard and tool results."""

    def __init__(self, message: str, *, attempts: list[dict[str, str]] | None = None, catalog_issue: str = "") -> None:
        """Preserve attempt and catalog diagnostics separately from the public failure message."""
        super().__init__(message)
        self.attempts = attempts or []
        self.catalog_issue = catalog_issue
