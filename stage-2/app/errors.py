"""API errors and strict JSON validation helpers (spec §4)."""
from __future__ import annotations


class ApiError(Exception):
    """An error response: `{"error": {"code": ..., "message": ...}}` with `status`."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message

    def body(self) -> dict:
        return {"error": {"code": self.code, "message": self.message}}


def invalid(message: str) -> ApiError:
    return ApiError(422, "validation_failed", message)


def not_found(message: str = "no such resource") -> ApiError:
    return ApiError(404, "not_found", message)


def conflict(code: str, message: str) -> ApiError:
    return ApiError(409, code, message)


def is_int(value) -> bool:
    """A JSON integer: not a boolean, not a float."""
    return type(value) is int  # pylint: disable=unidiomatic-typecheck


def require_object(value, where: str, required: tuple, optional: tuple = ()) -> dict:
    """`value` must be an object holding every `required` field and nothing unnamed."""
    if not isinstance(value, dict):
        raise invalid(f"{where} must be an object")
    for name in required:
        if name not in value:
            raise invalid(f"{where}.{name} is required")
    allowed = set(required) | set(optional)
    for name in value:
        if name not in allowed:
            raise invalid(f"{where}.{name} is not a known field")
    return value


def require_int(value, where: str, low: int | None = None, high: int | None = None) -> int:
    if not is_int(value):
        raise invalid(f"{where} must be an integer")
    if (low is not None and value < low) or (high is not None and value > high):
        raise invalid(f"{where} is out of range")
    return value


def require_str(value, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise invalid(f"{where} must be a non-empty string")
    return value


def require_location(value, where: str) -> tuple[int, int]:
    require_object(value, where, ("x", "y"))
    return (require_int(value["x"], f"{where}.x", 0, 399),
            require_int(value["y"], f"{where}.y", 0, 399))


def require_list(value, where: str) -> list:
    if not isinstance(value, list):
        raise invalid(f"{where} must be a list")
    return value
