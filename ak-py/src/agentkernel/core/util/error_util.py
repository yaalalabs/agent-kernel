from collections import deque
from typing import ClassVar


class GatewayError(Exception):
    """An error the LLM gateway answered a model call with: its HTTP status and its own message (#954, decision 4)."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message

    def __str__(self) -> str:
        return self.message

    @property
    def http_status(self) -> int:
        """The status a surface answers with: the gateway's, or 502 when it is not an HTTP error status."""
        return self.status_code if 400 <= self.status_code <= 599 else 502


class GatewayAdminError(Exception):
    """An LLM gateway admin-API call that failed (#954, decision 10). The detail is for logs only; users see MESSAGE."""

    MESSAGE: ClassVar[str] = "Internal server error"

    def __init__(self, operation: str, status_code: int | None, detail: str):
        # args hold only MESSAGE, so repr, tracebacks and a wrapper's str never carry the detail.
        super().__init__(self.MESSAGE)
        self.operation = operation
        self.status_code = status_code
        self.detail = detail

    def __str__(self) -> str:
        return self.MESSAGE


class ErrorCategory:
    RATE_LIMIT = "rate_limit"
    SERVER = "server"
    CONNECTION = "connection"
    AUTH = "auth"
    NOT_FOUND = "not_found"
    UNKNOWN = "unknown"


class ErrorUtil:
    _MAX_CHAIN_LINKS: ClassVar[int] = 20

    @staticmethod
    def gateway_error(error: BaseException) -> GatewayError | GatewayAdminError | None:
        """
        Finds a gateway error anywhere in an exception's cause/context chain, however a framework wrapped it.
        :param error: The exception caught.
        :return: The first GatewayError or GatewayAdminError found breadth-first, or None.
        """
        queue: deque[BaseException] = deque([error])
        seen: set[int] = set()
        while queue and len(seen) < ErrorUtil._MAX_CHAIN_LINKS:
            current = queue.popleft()
            if id(current) in seen:
                continue
            seen.add(id(current))
            if isinstance(current, (GatewayError, GatewayAdminError)):
                return current
            queue.extend(e for e in (current.__cause__, current.__context__) if e is not None)
        return None

    @staticmethod
    def error_text(error: BaseException) -> str:
        """
        The text a stream error path shows: a gateway error's own message, never the wrapper's, which may print it.
        :param error: The exception caught.
        :return: A GatewayError's message, GatewayAdminError.MESSAGE, else str(error).
        """
        found = ErrorUtil.gateway_error(error)
        return str(found) if found is not None else str(error)

    @staticmethod
    def _get_status_code(error: Exception) -> int | None:
        """Extracts HTTP status code from error attributes if they exist."""
        for attr in ["status_code", "code", "status"]:
            val = getattr(error, attr, None)
            if isinstance(val, int):
                return val
            if isinstance(val, str) and val.isdigit():
                return int(val)
        return None

    @staticmethod
    def _classify(error: Exception, status_code: int | None) -> str:
        """Categorizes the error based on code, name, or message content."""
        error_name = error.__class__.__name__.lower()
        message = str(error).lower()

        if status_code == 429:
            return ErrorCategory.RATE_LIMIT

        if status_code in [500, 502, 503, 504]:
            return ErrorCategory.SERVER

        if "timeout" in error_name or "connection" in error_name:
            return ErrorCategory.CONNECTION

        if "auth" in error_name or "unauthorized" in error_name:
            return ErrorCategory.AUTH

        if any(k in error_name for k in ["notfound", "invalid", "badrequest"]):
            return ErrorCategory.NOT_FOUND

        if any(t in message for t in ["overloaded", "temporarily unavailable", "high demand"]):
            return ErrorCategory.SERVER

        return ErrorCategory.UNKNOWN

    @staticmethod
    def _format_error_message(error: Exception) -> str:
        """Returns a clean string for the UI based on the error category."""
        status_code = ErrorUtil._get_status_code(error)
        category = ErrorUtil._classify(error, status_code)

        if category == ErrorCategory.RATE_LIMIT:
            return "Error: Too many requests. Please try again later."

        if category == ErrorCategory.SERVER:
            return "Error: The service is temporarily unavailable. Please try again."

        if category == ErrorCategory.CONNECTION:
            return "Error: Could not connect to the model provider. Please check your internet."

        if category == ErrorCategory.AUTH:
            return "Error: Invalid API configuration or credentials."

        if category == ErrorCategory.NOT_FOUND:
            return "Error: Invalid model or resource not found. Please check your configuration."

        message = " ".join(str(error).split()).strip()
        if message:
            return f"Error: {message}"

        return f"An unexpected error occurred: {error.__class__.__name__}"


def user_facing_error_message(error: Exception) -> str:
    """
    The text an adapter replies with when its run fails. A gateway error is re-raised instead, so every surface
    answers with the gateway's status and message (#954); only cost/ raises one, so without a cost block nothing changes.
    :raises GatewayError: If one is in the error's chain.
    :raises GatewayAdminError: If one is in the error's chain.
    """
    found = ErrorUtil.gateway_error(error)
    if found is error:
        raise found
    if found is not None:
        raise found from error
    return ErrorUtil._format_error_message(error)
