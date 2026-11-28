"""Bearer credentials used for an individual Google Speech stream."""

from google.auth.credentials import Credentials as BaseCredentials

class Credentials(BaseCredentials):
    """Wrap a CLI-issued token and associate requests with the billing project."""

    def __init__(self, token: str, *, quota_project_id: str | None = ...) -> None: ...
