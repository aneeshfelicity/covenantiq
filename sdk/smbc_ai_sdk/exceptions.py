class CovenantIQError(Exception):
    """Base SDK error."""

    def __init__(self, message: str = "", status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class CovenantIQNotFound(CovenantIQError):
    """404: missing or not accessible (identical by design)."""


class CovenantIQAuthError(CovenantIQError):
    """401/403."""
