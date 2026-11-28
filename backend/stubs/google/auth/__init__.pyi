"""Application-default discovery from the installed google-auth package."""

from google.auth.credentials import Credentials
from collections.abc import Sequence

def default(*, scopes: Sequence[str]) -> tuple[Credentials, str | None]: ...
