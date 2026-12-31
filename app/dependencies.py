from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

from app.config import settings
from app.database import get_database
from app.utils.security import decode_token
from app.utils.school import is_multi_user
from app.models.user import UserRole

security = HTTPBearer()


async def get_current_user(credentials: HTTPAuthorizationCredentials = Depends(security)):
    """Get current user from JWT token."""
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    token = credentials.credentials
    payload = decode_token(token)
    if payload is None:
        raise credentials_exception

    user_id = payload.get("sub")
    if user_id is None:
        raise credentials_exception

    db = get_database()

    # Check if token is blacklisted
    blacklisted = await db.blacklisted_tokens.find_one({"token": token})
    if blacklisted:
        raise credentials_exception

    user = await db.users.find_one({"id": user_id})

    if user is None:
        raise credentials_exception

    return user


# Std 1-8 (school18): routes that stay on the account, not on the active user (sign-in, users/PIN, support, logs, share).
ACCOUNT_PATHS = ("/api/auth", "/api/students", "/api/features", "/api/support", "/api/activity-logs", "/api/share", "/api/question-reports", "/api/subscriptions")


async def get_current_account(current_user: dict = Depends(get_current_user)):
    """The signed-in account itself (never scoped to an Std 1-8 user)."""
    _check_active(current_user)
    return current_user


async def get_current_active_user(request: Request, current_user: dict = Depends(get_current_user)):
    """Get current active and verified user.

    Std 1-8: once the account's users are set up, the app sends the active user in X-Student-Id and the data
    routes see that user's id as current_user["id"] (tests, attempts, daily practice, papers, performance are
    per user). The account id stays in current_user["account_id"].
    """
    _check_active(current_user)
    if not is_multi_user() or not current_user.get("students_setup_done") or request.url.path.startswith(ACCOUNT_PATHS):
        return current_user
    student_id = request.headers.get("x-student-id")
    if not student_id:
        raise HTTPException(status_code=400, detail="Choose a user first")
    student = await get_database().students.find_one({"id": student_id, "user_id": current_user["id"]}, {"_id": 0})
    if not student:
        raise HTTPException(status_code=403, detail="This user is not in your account")
    return {**current_user, "id": student["id"], "account_id": current_user["id"], "student": student}


def _check_active(current_user: dict):
    if not current_user.get("is_active"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is not active"
        )

    if not current_user.get("is_verified"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is not verified"
        )
