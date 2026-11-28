"""Keep provider errors useful without putting response bodies in public diagnostics."""

from enum import IntEnum


class Outcome(IntEnum):
    """Child exit codes are the only provider-controlled process output read by the parent."""

    passed = 0
    configuration = 10
    authentication = 11
    quota = 12
    unavailable = 13
    contract = 14
    timeout = 15
    internal = 16


class ContractError(ValueError):
    """The provider returned a result outside the application's accepted contract."""


def require(condition: bool) -> None:
    """Reject unexpected behavior even when Python assertions are disabled."""
    if not condition:
        raise ContractError()


def classify(error: Exception) -> Outcome:
    """Walk wrapped transport errors. Only a fixed category leaves the sandbox."""
    current: BaseException | None = error
    while current:
        status = getattr(getattr(current, "response", None), "status_code", None)
        msg = str(current).lower()
        if status in (402, 429) or any(
            x in msg for x in ("quota", "rate limit", "credits", "billing")
        ):
            return Outcome.quota
        if status in (401, 403) or any(
            x in msg
            for x in (
                "credential",
                "authentication",
                "permission",
                "api key",
                "unauthorized",
            )
        ):
            return Outcome.authentication
        if isinstance(current, TimeoutError) or "timed out" in msg:
            return Outcome.timeout
        if isinstance(current, ContractError):
            return Outcome.contract
        current = current.__cause__
    if isinstance(error, (FileNotFoundError, ImportError)):
        return Outcome.configuration
    if isinstance(error, (AttributeError, TypeError, NameError)):
        return Outcome.internal
    return Outcome.unavailable
