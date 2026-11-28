"""Google's ADC discovery failure exposed by google-auth."""

class DefaultCredentialsError(Exception):
    """Application-default discovery could not provide usable credentials."""
