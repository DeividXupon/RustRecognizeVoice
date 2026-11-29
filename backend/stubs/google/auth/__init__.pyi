"""File-based credential loading from the installed google-auth package."""

from google.auth.credentials import Credentials
from collections.abc import Sequence

def load_credentials_from_file(
    filename: str, *, scopes: Sequence[str]
) -> tuple[Credentials, str | None]: ...
