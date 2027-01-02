"""Admin dashboard: on/off switches for every app (`/switches`), the 7 exam apps and the 3 school apps.

A switch is a flag document in the app's own `feature_flags` collection (the same one the backend reads with
`flag_on`), so a change works at once, with no deploy or restart. Only the switches listed in SWITCHES can be
changed here. Turning one ON is refused while a setting it needs is empty. Every change goes to the admin audit.
  GET /switches                     every app x every switch: on/off, test list size, who changed it, ready or not
  PUT /switches/{app}/{key}         {"enabled": true|false}
  PUT /switches/{app}/{key}/rules   {"rules": [{platforms, users, min_app_version, max_app_version}]} (2027-01-02)
Every on/off flag the app has is listed, plus the known ones below (created OFF on first change). A rule turns the
switch on for the requests it matches (platform android/ios/web, user ids, version range; every part optional), the
same rules the app backend reads (app/utils/feature_flags.py on Develop, be#114).
  GET /switches/history             the last switch changes
Secrets are never returned: for a needed setting only "filled or empty" is sent.
"""
from datetime import datetime
import re
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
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


# On/off switches every app may get, with a plain label; any other on/off flag found in an app is listed by its key.
KNOWN: Dict[str, Dict[str, str]] = {
    "payments": {"label": "Payments", "help": "Buying in the app/web app. Pro starts only when Payments AND Pro plans are both on."},
    "subscriptions": {"label": "Pro plans", "help": "Pro gating (free tier + Pro). Needs Payments on too."},
    "subscriptions_ios": {"label": "Pro on iPhone", "help": "iPhone gets Pro only when this is on too (Apple in-app purchase approved)."},
    "dpt_reattempt": {"label": "DPT re-attempt", "help": "Students can re-attempt the daily practice test."},
    "performance_dashboard": {"label": "Performance dashboard", "help": "The performance dashboard screen."},
    "performance_ai": {"label": "Performance AI", "help": "AI insights on the performance dashboard."},
    "social_links": {"label": "Follow us links", "help": "Follow us section in Profile."},
    "qverify": {"label": "QVerify", "help": "Internal question-verification app access."},
}
PLATFORM_CHOICES = ("android", "ios", "web")
VERSION_RE = re.compile(r"^\d+(\.\d+){0,3}$")
MAX_RULES, MAX_RULE_USERS = 20, 100


def _info(key: str) -> Dict[str, str]:
    return SWITCHES.get(key) or KNOWN.get(key) or {"label": key, "help": ""}


def _is_switch(doc: dict) -> bool:
    return (doc.get("type") or "bool") == "bool" and not str(doc.get("key", "")).startswith("server_")


def _filled(doc: dict) -> bool:
    value = (doc or {}).get("value")
    return bool(str(value).strip()) if value is not None else False


async def _state(app: str) -> Dict[str, Any]:
    db = any_app_db(app)
    docs = {d["key"]: d async for d in db.feature_flags.find({}, {"_id": 0}) if d.get("key")}
    keys = list(SWITCHES) + [k for k in KNOWN if k not in SWITCHES]
    keys += sorted(k for k, d in docs.items() if k not in keys and _is_switch(d))
    out = {}
    for key in keys:
        sw = SWITCHES.get(key) or {"needs": []}
        d = docs.get(key) or {}
        missing = [n for n in sw["needs"] if not _filled(docs.get(n))]
        out[key] = {
            "exists": bool(d), "enabled": bool(d.get("enabled")),
            "test_users": len(d.get("allow_users") or []), "blocked_users": len(d.get("deny_users") or []),
            "rollout_percent": d.get("rollout_percent"), "platforms": d.get("platforms") or [],
            "min_app_version": d.get("min_app_version"), "max_app_version": d.get("max_app_version"),
            "rules": [_clean_rule(r) for r in (d.get("rules") or []) if isinstance(r, dict)],
            "updated_by": d.get("updated_by"), "updated_at": d.get("updated_at"),
            "ready": not missing, "missing": missing,
        }
    return out


def _clean_rule(r: dict) -> Dict[str, Any]:
    return {"platforms": list(r.get("platforms") or []), "users": list(r.get("users") or []),
            "min_app_version": r.get("min_app_version") or None, "max_app_version": r.get("max_app_version") or None}


@router.get("")
async def list_switches():
    rows: List[dict] = []
    for app, (name, _db, _render) in ALL_APPS.items():
        try:
            rows.append({"app": app, "name": name, "switches": await _state(app)})
        except Exception as e:  # one unreachable app must not hide the others
            rows.append({"app": app, "name": name, "error": type(e).__name__})
    keys: List[str] = []
    for r in rows:
        keys += [k for k in (r.get("switches") or {}) if k not in keys]
    return {"data": {"switches": [{"key": k, **{f: _info(k)[f] for f in ("label", "help")}} for k in keys], "apps": rows}}


class Change(BaseModel):
    enabled: bool


@router.put("/{app}/{key}")
async def set_switch(app: str, key: str, body: Change, request: Request, session: dict = Depends(require_admin_session)):
    before = await _switch_or_404(app, key)
    if body.enabled and not before["ready"]:
        raise HTTPException(status_code=400, detail="Fill these settings first: " + ", ".join(before["missing"]))
    by = await _by(session)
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
    return {"data": (await _state(app))[key], "message": f"{_info(key)['label']} {'ON' if body.enabled else 'OFF'} for {ALL_APPS[app][0]}"}


async def _switch_or_404(app: str, key: str) -> Dict[str, Any]:
    if app not in ALL_APPS:
        raise HTTPException(status_code=404, detail="Unknown app")
    state = await _state(app)
    if key not in state:
        raise HTTPException(status_code=404, detail="Unknown switch")
    return state[key]


async def _by(session: dict) -> str:
    admin = await panel().admins.find_one({"id": session["admin_id"]}, {"_id": 0, "whatsapp_number": 1}) or {}
    return f"admin {admin.get('whatsapp_number') or session['admin_id']} (dashboard)"


class Rule(BaseModel):
    platforms: List[str] = Field(default_factory=list)
    users: List[str] = Field(default_factory=list)
    min_app_version: Optional[str] = None
    max_app_version: Optional[str] = None


class Rules(BaseModel):
    rules: List[Rule] = Field(default_factory=list)


async def _check_rules(app: str, rules: List[Rule]) -> List[Dict[str, Any]]:
    if len(rules) > MAX_RULES:
        raise HTTPException(status_code=400, detail=f"At most {MAX_RULES} rules")
    clean, wanted = [], set()
    for i, r in enumerate(rules, 1):
        platforms = sorted({p.strip().lower() for p in r.platforms if p.strip()})
        bad = [p for p in platforms if p not in PLATFORM_CHOICES]
        if bad:
            raise HTTPException(status_code=400, detail=f"Rule {i}: unknown platform {', '.join(bad)} (use android, ios, web)")
        users = list(dict.fromkeys(u.strip() for u in r.users if u.strip()))
        if len(users) > MAX_RULE_USERS:
            raise HTTPException(status_code=400, detail=f"Rule {i}: at most {MAX_RULE_USERS} user ids")
        lo, hi = (r.min_app_version or "").strip() or None, (r.max_app_version or "").strip() or None
        for v in (lo, hi):
            if v and not VERSION_RE.match(v):
                raise HTTPException(status_code=400, detail=f"Rule {i}: version '{v}' must look like 1.4.2")
        if lo and hi and tuple(map(int, lo.split("."))) > tuple(map(int, hi.split("."))):
            raise HTTPException(status_code=400, detail=f"Rule {i}: From version is after To version")
        if not (platforms or users or lo or hi):
            raise HTTPException(status_code=400, detail=f"Rule {i} is empty: tick a platform, add a user id or a version")
        wanted.update(users)
        clean.append({"platforms": platforms, "users": users, "min_app_version": lo, "max_app_version": hi})
    if wanted:
        found = {u["id"] async for u in any_app_db(app).users.find({"id": {"$in": list(wanted)}}, {"_id": 0, "id": 1})}
        unknown = sorted(wanted - found)
        if unknown:
            raise HTTPException(status_code=400, detail=f"No such user in {ALL_APPS[app][0]}: {', '.join(unknown)}")
    return clean


@router.put("/{app}/{key}/rules")
async def set_rules(app: str, key: str, body: Rules, request: Request, session: dict = Depends(require_admin_session)):
    before = await _switch_or_404(app, key)
    rules = await _check_rules(app, body.rules)
    try:
        await any_edit_db(app).feature_flags.update_one(
            {"key": key},
            {"$set": {"rules": rules, "updated_by": await _by(session), "updated_at": datetime.utcnow()},
             "$setOnInsert": {"enabled": False, "platforms": [], "allow_users": [], "deny_users": []}},
            upsert=True,
        )
    except OperationFailure as e:
        if e.code == 13:
            raise HTTPException(status_code=503, detail="The dashboard's editing login may not change switches in this app yet (database permission on feature_flags).")
        raise
    await audit("switch_rules_changed", session["admin_id"], request, app=app, key=key, old=before["rules"], new=rules)
    return {"data": (await _state(app))[key], "message": f"{_info(key)['label']} rules saved for {ALL_APPS[app][0]} ({len(rules)} rule{'s' if len(rules) != 1 else ''})"}


@router.get("/history")
async def history():
    rows = await panel().admin_audit.find({"action": {"$in": ["switch_changed", "switch_rules_changed"]}}, {"_id": 0, "ip": 0}).sort("at", -1).to_list(50)
    ids = list({r.get("admin_id") for r in rows if r.get("admin_id")})
    names = {a["id"]: a.get("whatsapp_number") async for a in panel().admins.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "whatsapp_number": 1})}
    for r in rows:
        r["admin"] = names.get(r.get("admin_id"))
        r["app_name"] = ALL_APPS.get((r.get("detail") or {}).get("app"), ("?",))[0]
    return {"data": rows}
