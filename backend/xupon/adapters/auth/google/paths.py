"""Select the credential file shared by Google login, status and worker authentication."""

import os
from pathlib import Path


def private_adc_path() -> Path:
    """Locate the credentials issued through this installation's dashboard."""
    root = Path(os.environ.get("XUPON_ROOT", "."))
    return root / "data/dashboard/google/application_default_credentials.json"


def credential_path() -> Path:
    """Honor an explicitly selected file or use the installation's credentials."""
    explicit = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    return Path(explicit) if explicit else private_adc_path()


def credentials_configured() -> bool:
    """Report whether the selected file exists and its path is accessible."""
    try:
        return credential_path().is_file()
    except OSError:
        return False
