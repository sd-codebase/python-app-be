from fastapi import HTTPException


def fail(status: int, code: str, message: str, **extra) -> HTTPException:
    """All errors look like {"detail": {"code": "...", "message": "...", ...extra}}."""
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})
