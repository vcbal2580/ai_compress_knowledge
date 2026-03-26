class AIWarehouseError(Exception):
    """Base exception for all AI Warehouse errors."""


class UnauthorizedError(AIWarehouseError):
    """Invalid or missing API key."""


class QuotaExceededError(AIWarehouseError):
    """Tenant has exceeded their usage quota."""

    def __init__(self, message: str, reset_at: str = ""):
        super().__init__(message)
        self.reset_at = reset_at


class NotFoundError(AIWarehouseError):
    """Requested resource does not exist."""


class CompressionError(AIWarehouseError):
    """Compression pipeline encountered an error."""
