"""The copied routes ask for an admin user; here that is the signed-in dashboard admin."""
from fastapi import Depends

from app.admin.auth import require_admin_session


async def require_admin(session: dict = Depends(require_admin_session)) -> dict:
    return {"id": session["admin_id"], "full_name": "Admin", "role": "admin", "is_active": True, "is_verified": True}


get_current_active_user = require_admin
