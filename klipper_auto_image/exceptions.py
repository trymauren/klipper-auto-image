class InvalidConfigError(ValueError):
    pass


class MoonrakerError(Exception):
    """Base class for all errors raised when talking to Moonraker."""


class MoonrakerConnectionError(MoonrakerError, ConnectionError):
    """Not connected, or the connection was lost before a reply arrived."""


# class MoonrakerTimeoutError(MoonrakerError, TimeoutError):
#     """No reply to an RPC call within the timeout."""
#
#     def __init__(self, method: str, timeout: float):
#         super().__init__(f"No reply to '{method}' within {timeout:.1f}s")
#         self.method = method
#         self.timeout = timeout


class MoonrakerRPCError(MoonrakerError):
    """Moonraker replied with a JSON-RPC error, or with a malformed response."""

    def __init__(self, method: str, code: int | None, message: str):
        super().__init__(f"'{method}' failed ({code}): {message}")
        self.method = method
        self.code = code
        self.message = message


class KlippyNotReadyError(MoonrakerRPCError):
    """The call failed because Klippy is not connected or not ready."""
