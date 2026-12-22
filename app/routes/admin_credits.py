"""Admin dashboard API for credits: a user's wallet and ledger, and manual adjustments (`/admin/credits`).
Lives on the admin-ui-api branch only. The app-facing endpoints are in credits.py."""
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.database import get_database
from app.dependencies import require_admin
from app.models.response import APIResponse
from app.routes.feature_flags import get_setting
from app.utils import credits as cr

admin_router = APIRouter(prefix="/admin/credits", tags=["admin-credits"])


@admin_router.get("/{user_id}", response_model=APIResponse[Dict[str, Any]])
async def admin_wallet(user_id: str, admin: dict = Depends(require_admin)):
    db = get_database()
    balance = await cr.get_balance(db, user_id)
    rows = [r async for r in db.credit_ledger.find({"user_id": user_id}, {"_id": 0}).sort("at", -1).limit(300)]
    return APIResponse(message="OK", data={"balance": balance, "ledger": rows})


class Adjust(BaseModel):
    amount: int = Field(..., description="Positive adds credits, negative takes them away")
    reason: str = Field(..., min_length=3, max_length=200)


@admin_router.post("/{user_id}/adjust", response_model=APIResponse[Dict[str, Any]])
async def admin_adjust(user_id: str, data: Adjust, admin: dict = Depends(require_admin)):
    db = get_database()
    if data.amount == 0:
        raise HTTPException(status_code=400, detail="Amount cannot be 0")
    if not await db.users.find_one({"id": user_id}, {"_id": 1}):
        raise HTTPException(status_code=404, detail="User not found")
    cap = await get_setting(db, "credit_admin_max_adjust", 5000)
    if abs(data.amount) > cap:
        raise HTTPException(status_code=400, detail=f"Largest allowed adjustment is {cap}")
    free = await get_setting(db, "credit_free_grant", cr.DEFAULT_FREE_GRANT)
    try:
        if data.amount > 0:
            balance = await cr.grant(db, user_id, data.amount, "admin_credit", {}, None, data.reason, admin["id"], free_grant=free)
        else:
            balance = await cr.spend(db, user_id, -data.amount, "admin_debit", {}, None, data.reason, admin["id"], free_grant=free)
    except cr.InsufficientCredits as e:
        raise HTTPException(status_code=400, detail=f"The balance is only {e.balance}")
    return APIResponse(message="Saved", data={"balance": balance})
