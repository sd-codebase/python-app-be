"""Admin dashboard: on/off switches for every app (`/switches`), the 7 exam apps and the 3 school apps.

A switch is a flag document in the app's own `feature_flags` collection (the same one the backend reads with
`flag_on`), so a change works at once, with no deploy or restart. Only the switches listed in SWITCHES can be
changed here. Turning one ON is refused while a setting it needs is empty. Every change goes to the admin audit.
  GET /switches                     every app x every switch: on/off, test list size, who changed it, ready or not
  PUT /switches/{app}/{key}         {"enabled": true|false}
  GET /switches/history             the last switch changes
Secrets are never returned: for a needed setting only "filled or empty" is sent.
"""
from datetime import datetime
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from pymongo.errors import OperationFailure

from app.admin.auth import audit, require_admin_session
from app.admin.db import ALL_APPS, any_app_db, any_edit_db, panel

router = APIRouter(prefix="/switches", tags=["admin-switches"], dependencies=[Depends(require_admin_session)])

# key: label, what it does, settings that must be filled before it can be turned ON
SWITCHES: Dict[str, Dict[str, Any]] = {
    "sms_otp": {
        "label": "SMS OTP",
        "help": "ON also sends the login OTP by SMS (Fast2SMS) next to WhatsApp. One SMS per number per minute, about Rs 0.25 each.",
        "needs": ["server_fast2sms_api_key", "server_fast2sms_sender_id", "server_fast2sms_message_id"],
    },
}


def _filled(doc: dict) -> bool:
    value = (doc or {}).get("value")
    return bool(str(value).strip()) if value is not None else False


async def _state(app: str) -> Dict[str, Any]:
    db = any_app_db(app)
    keys = list(SWITCHES) + [n for s in SWITCHES.values() for n in s["needs"]]
    docs = {d["key"]: d async for d in db.feature_flags.find({"key": {"$in": keys}}, {"_id": 0})}
    out = {}
    for key, sw in SWITCHES.items():
        d = docs.get(key) or {}
        missing = [n for n in sw["needs"] if not _filled(docs.get(n))]
        out[key] = {
            "exists": bool(d), "enabled": bool(d.get("enabled")),
            "test_users": len(d.get("allow_users") or []),
            "rollout_percent": d.get("rollout_percent"), "platforms": d.get("platforms") or [],
            "updated_by": d.get("updated_by"), "updated_at": d.get("updated_at"),
            "ready": not missing, "missing": missing,
        }
    return out


@router.get("")
async def list_switches():
    rows: List[dict] = []
    for app, (name, _db, _render) in ALL_APPS.items():
        try:
            rows.append({"app": app, "name": name, "switches": await _state(app)})
        except Exception as e:  # one unreachable app must not hide the others
            rows.append({"app": app, "name": name, "error": type(e).__name__})
    return {"data": {"switches": [{"key": k, "label": s["label"], "help": s["help"]} for k, s in SWITCHES.items()], "apps": rows}}


class Change(BaseModel):
    enabled: bool


@router.put("/{app}/{key}")
async def set_switch(app: str, key: str, body: Change, request: Request, session: dict = Depends(require_admin_session)):
    if key not in SWITCHES:
        raise HTTPException(status_code=404, detail="Unknown switch")
    if app not in ALL_APPS:
        raise HTTPException(status_code=404, detail="Unknown app")
    before = (await _state(app))[key]
    if body.enabled and not before["ready"]:
        raise HTTPException(status_code=400, detail="Fill these settings first: " + ", ".join(before["missing"]))
    admin = await panel().admins.find_one({"id": session["admin_id"]}, {"_id": 0, "whatsapp_number": 1}) or {}
    by = f"admin {admin.get('whatsapp_number') or session['admin_id']} (dashboard)"
    now = datetime.utcnow()
    try:
        await any_edit_db(app).feature_flags.update_one(
            {"key": key},
            {"$set": {"enabled": body.enabled, "updated_by": by, "updated_at": now},
             "$setOnInsert": {"platforms": [], "allow_users": [], "deny_users": []}},
            upsert=True,
        )
    except OperationFailure as e:
        if e.code == 13:  # Unauthorized
            raise HTTPException(status_code=503, detail="The dashboard's editing login may not change switches in this app yet (database permission on feature_flags).")
        raise
    await audit("switch_changed", session["admin_id"], request, app=app, key=key, old=before["enabled"], new=body.enabled)
    return {"data": (await _state(app))[key], "message": f"{SWITCHES[key]['label']} {'ON' if body.enabled else 'OFF'} for {ALL_APPS[app][0]}"}


@router.get("/history")
async def history():
    rows = await panel().admin_audit.find({"action": "switch_changed"}, {"_id": 0, "ip": 0}).sort("at", -1).to_list(50)
    ids = list({r.get("admin_id") for r in rows if r.get("admin_id")})
    names = {a["id"]: a.get("whatsapp_number") async for a in panel().admins.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "whatsapp_number": 1})}
    for r in rows:
        r["admin"] = names.get(r.get("admin_id"))
        r["app_name"] = ALL_APPS.get((r.get("detail") or {}).get("app"), ("?",))[0]
    return {"data": rows}
