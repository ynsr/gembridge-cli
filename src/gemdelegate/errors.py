"""errors.py: structured error types and exit-code mapping."""

from __future__ import annotations

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_NETWORK = 3
EXIT_PARTIAL = 4

ERROR_EXIT_CODES: dict[str, int] = {
    "MODEL_NOT_FOUND": EXIT_ERROR,
    "UI_SELECTOR_FAILED": EXIT_ERROR,
    "RESPONSE_TIMEOUT": EXIT_ERROR,
    "BROWSER_LAUNCH_FAILED": EXIT_ERROR,
    "INVALID_INPUT": EXIT_USAGE,
    "CONFIG_ERROR": EXIT_USAGE,
    "PROFILE_NOT_FOUND": EXIT_USAGE,
    "NO_PROFILE_AVAILABLE": EXIT_USAGE,
    "PROXY_UNREACHABLE": EXIT_NETWORK,
    "TIMEZONE_MISMATCH": EXIT_NETWORK,
    "TIMEZONE_CHECK_FAILED": EXIT_NETWORK,
    "LOGIN_REQUIRED": EXIT_NETWORK,
    "VERIFICATION_REQUIRED": EXIT_NETWORK,
    "PROFILE_BUSY": EXIT_NETWORK,
    "NETWORK_ERROR": EXIT_NETWORK,
    "PARTIAL_RESPONSE": EXIT_PARTIAL,
}


def exit_code_for(code: str) -> int:
    """Return process exit code (1..4) for a symbolic Gemdelegate error code."""
    return ERROR_EXIT_CODES.get(code, EXIT_ERROR)


class GemdelegateError(Exception):
    """Domain error with machine code, human message, and recovery hint."""

    def __init__(self, code: str, message: str, hint: str = "", exit_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.exit_code = exit_code if exit_code is not None else exit_code_for(code)

    def to_dict(self) -> dict[str, dict[str, str]]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "hint": self.hint,
            }
        }
