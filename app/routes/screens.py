"""Screens the apps paint from a schema.

`GET /public/screens/{name}` is the layout: every element, style, text, data source and action.
`GET /screens/{name}/data` is what one signed-in student sees in it.
Layouts live in the database, per app, with every version kept (table ui_screens).
"""
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Request
from pymongo.errors import DuplicateKeyError

from app.database import get_database
from app.dependencies import get_current_active_user, require_admin
from app.models.response import APIResponse
from app.routes import dpp, pyq, test_attempts
from app.tenant import current_app_id, use_app
from app.utils.rate_limiter import limiter

router = APIRouter(tags=["screens"])

_DIR = Path(__file__).resolve().parent.parent / "screens"
_NAME = re.compile(r"^[a-z][A-Za-z0-9_]{0,40}$")
# what the engine in the apps can paint; an app ignores a type it does not know
ELEMENTS = {"view", "text", "touch", "scroll", "icon", "gradient", "spinner", "ad", "sheet", "ring", "statusbar", "gauge", "modal", "slot"}


def validate(screen: Dict[str, Any], name: str, shared: Dict[str, Any] | None = None) -> None:
    """Raise ValueError when the engine could not paint this."""
    if screen.get("schema") != 1 or screen.get("screen") != name:
        raise ValueError("schema must be 1 and screen must match the name")
    if name == "kit":
        _validate_kit(screen)
        return
    components = screen.get("components", {})
    shared = shared or {}

    def walk(node: Any, where: str) -> None:
        if not isinstance(node, dict):
            raise ValueError(f"{where}: an element must be an object")
        if "use" in node:
            if node["use"] not in components and node["use"] not in shared:
                raise ValueError(f"{where}: unknown component {node['use']}")
        elif node.get("type") not in ELEMENTS:
            raise ValueError(f"{where}: unknown type {node.get('type')}")
        for i, child in enumerate(node.get("children", [])):
            walk(child, f"{where}.{i}")

    walk(screen.get("root"), "root")
    for key, component in components.items():
        walk(component, key)
    for key, source in screen.get("data", {}).items():
        if source.get("source") == "api" and not str(source.get("path", "")).startswith("/api/"):
            raise ValueError(f"data.{key}: only paths on our own server")


def _validate_kit(kit: Dict[str, Any]) -> None:
    """The kit is what all screens share: theme, text styles, icons, components."""
    theme = kit.get("theme") or {}
    if not all(isinstance(theme.get(k), dict) for k in ("light", "dark", "type", "streak")):
        raise ValueError("theme needs light, dark, type and streak")
    if not isinstance(kit.get("icons"), dict) or not isinstance(kit.get("components"), dict):
        raise ValueError("icons and components must be objects")


def _default(name: str) -> Dict[str, Any] | None:
    """The layout shipped with the server; None for a screen that exists only in the database."""
    if not _NAME.match(name):
        raise HTTPException(status_code=404, detail="Screen not found")
    path = _DIR / f"{name}.json"
    if not path.is_file():
        return None
    screen = json.loads(path.read_text(encoding="utf-8"))
    if name == "kit":
        colors = json.loads((_DIR / "colors.json").read_text(encoding="utf-8"))[current_app_id()]
        for mode in ("light", "dark"):
            screen["theme"][mode] = {**screen["theme"][mode], **colors}
    return screen


async def _latest(db, name: str) -> dict | None:
    return await db.ui_screens.find_one({"name": name}, {"_id": 0}, sort=[("version", -1)])


async def _publish(db, name: str, screen: dict, source: str, by: str | None = None) -> dict:
    """Add the next version. Old versions are kept, so any of them can be brought back."""
    for attempt in (1, 2, 3):
        last = await _latest(db, name)
        row = {"name": name, "version": (last["version"] if last else 0) + 1, "screen": screen,
               "source": source, "created_by": by, "created_at": datetime.utcnow()}
        try:
            await db.ui_screens.insert_one(dict(row))
            return row
        except DuplicateKeyError:
            if attempt == 3:
                raise  # someone else published at the same moment, three times over


async def _current(db, name: str) -> dict:
    """What the apps get: the newest version in the database. The file only fills the database: the
    first time, and again when it changes while this app is still on the default."""
    default = _default(name)
    last = await _latest(db, name)
    if default is None:
        if last is None:
            raise HTTPException(status_code=404, detail="Screen not found")
    elif last is None or (last["source"] == "default" and last["screen"] != default):
        try:
            last = await _publish(db, name, default, "default")
        except DuplicateKeyError:
            last = await _latest(db, name)
    return last


def _complete_kit(kit: dict) -> dict:
    """A kit saved earlier may lack a component, icon or text style that a newer screen uses:
    the shipped ones fill the gaps, and everything saved wins."""
    default = _default("kit")
    return {**kit,
            "components": {**default["components"], **kit["components"]},
            "icons": {**default["icons"], **kit["icons"]},
            "theme": {**kit["theme"], "type": {**default["theme"]["type"], **kit["theme"]["type"]}}}


@router.get("/public/screens/{name}", response_model=APIResponse[Dict[str, Any]])
@limiter.limit("240/minute")
async def get_screen(request: Request, name: str):
    screen = (await _current(get_database(), name))["screen"]
    return APIResponse(message="OK", data=_complete_kit(screen) if name == "kit" else screen)


@router.get("/admin/screens/{name}/versions", response_model=APIResponse[list])
async def screen_versions(name: str, admin: dict = Depends(require_admin)):
    db = get_database()
    await _current(db, name)
    rows = await db.ui_screens.find({"name": name}, {"_id": 0, "screen": 0}).sort("version", -1).to_list(length=100)
    return APIResponse(message="OK", data=rows)


@router.put("/admin/screens/{name}", response_model=APIResponse[Dict[str, Any]])
async def save_screen(name: str, screen: Dict[str, Any], all_apps: bool = False,
                      admin: dict = Depends(require_admin)):
    """Publish a new layout for this app, or with all_apps=true for every app. An empty object goes
    back to the default."""
    default = _default(name)
    if screen:
        try:
            shared = {} if name == "kit" else (await _current(get_database(), "kit"))["screen"]["components"]
            validate(screen, name, shared)
        except (ValueError, AttributeError, TypeError) as error:
            raise HTTPException(status_code=422, detail=str(error))
    elif default is None:
        raise HTTPException(status_code=404, detail="This screen has no default to go back to")
    versions = {}
    home = current_app_id()
    for app_id in (json.loads((_DIR / "colors.json").read_text(encoding="utf-8")) if all_apps else [home]):
        with use_app(app_id):
            # each app keeps its own default (the kit's colours differ per app)
            content = screen or _default(name)
            if screen and name == "kit" and app_id != home:
                colors = json.loads((_DIR / "colors.json").read_text(encoding="utf-8"))[app_id]
                theme = {**screen["theme"], **{m: {**screen["theme"][m], **colors} for m in ("light", "dark")}}
                content = {**screen, "theme": theme}
            row = await _publish(get_database(), name, content, "saved" if screen else "default", admin["id"])
            versions[app_id] = row["version"]
    return APIResponse(message="Saved", data={"version": versions[home], "versions": versions})


@router.post("/admin/screens/{name}/versions/{version}/publish", response_model=APIResponse[Dict[str, Any]])
async def republish(name: str, version: int, admin: dict = Depends(require_admin)):
    """Roll back: an older version becomes the newest one."""
    _default(name)  # refuses a bad name
    db = get_database()
    old = await db.ui_screens.find_one({"name": name, "version": version}, {"_id": 0})
    if not old:
        raise HTTPException(status_code=404, detail="No such version")
    row = await _publish(db, name, old["screen"], "saved", admin["id"])
    return APIResponse(message="Published", data={"version": row["version"]})


# ---------- result of a test, paper or daily set ----------

def _accuracy(correct: int, wrong: int, partial: int = 0, results: list | None = None) -> float:
    """(fully correct + partial credit) / attempted. A partial answer is worth its marks over the full
    marks of a correct answer of the same type in the attempt; half when that cannot be worked out."""
    attempted = correct + wrong + partial
    if attempted <= 0:
        return 0
    credit = 0.0
    if partial > 0:
        results = results or []
        full: dict = {}
        for r in results:
            if r.get("status") == "correct" and (r.get("marks_awarded") or 0) > 0:
                full[r.get("type") or ""] = max(full.get(r.get("type") or "", 0), r["marks_awarded"])
        counted = 0
        for r in results:
            if r.get("status") != "partial":
                continue
            top, got = full.get(r.get("type") or ""), r.get("marks_awarded") or 0
            credit += min(1, got / top) if top and got > 0 else 0.5
            counted += 1
        credit += max(0, partial - counted) * 0.5
    return min(100, (correct + credit) / attempted * 100)


def _plain(n) -> str:
    n = float(n or 0)
    return str(int(n)) if n.is_integer() else repr(n)


def _result(a: dict, *, title: str, badge: str, correct: int, wrong: int, unanswered: int, seconds, accuracy: float) -> dict:
    total = int(seconds or 0)
    h, m, s = total // 3600, total % 3600 // 60, total % 60
    return {
        "title": _title(title), "badge": badge, "score": _plain(a.get("score")), "max": _plain(a.get("max_score")),
        "accuracy": accuracy, "accuracyText": f"{accuracy:.1f}",
        "band": "good" if accuracy >= 70 else "average" if accuracy >= 40 else "poor",
        "correct": correct, "wrong": wrong, "unanswered": unanswered,
        "time": f"{h}h {m}m" if h else f"{m}m {s}s", "rank": None, "date": None, "subjects": [], "notCounted": 0,
    }


@router.get("/screens/result/data", response_model=APIResponse[Dict[str, Any]])
async def test_result_data(attempt_id: str, user: dict = Depends(get_current_active_user)):
    a = (await test_attempts.get_attempt_detail(attempt_id, current_user=user))["data"]
    correct = a["correct_count"] + (a["partial_count"] or 0)
    result = _result(a, title=a["test_name"], badge=_type_label(a["test_type"]), correct=correct, wrong=a["wrong_count"],
                     unanswered=a["unanswered"], seconds=a["time_taken_seconds"],
                     accuracy=_accuracy(a["correct_count"], a["wrong_count"], a["partial_count"] or 0, a["results"])
                     if a["total_questions"] > 0 else 0)
    rank = a["rank_prediction"]
    if rank:
        result["rank"] = {"percentile": f"{rank['percentile']:.1f}", "lower": rank["rank_range"]["lower"],
                          "upper": rank["rank_range"]["upper"], "year": rank["prediction_data_year"]}
    return APIResponse(message="OK", data=result)


@router.get("/screens/practice-result/data", response_model=APIResponse[Dict[str, Any]])
async def practice_result_data(kind: str, attempt_id: str, user: dict = Depends(get_current_active_user)):
    if kind not in ("pyq", "dpp"):
        raise HTTPException(status_code=404, detail="No such kind")
    source = pyq if kind == "pyq" else dpp
    a = (await source.review_attempt(attempt_id, current_user=user))["data"]
    if kind == "pyq":
        number = f" · Attempt {a['attempt_no']}" if a.get("attempt_no") else ""
        title, badge = f"{a.get('paper_title') or 'Paper'}{number}", "PYQ"
    else:
        title, badge = a.get("subject_name") or "Daily Practice", "Daily Practice"
    correct, wrong = a.get("correct_count") or 0, a.get("wrong_count") or 0
    result = _result(a, title=title, badge=badge, correct=correct, wrong=wrong, unanswered=a.get("unanswered") or 0,
                     seconds=a.get("time_spent_sec"),
                     accuracy=int(correct / (correct + wrong) * 1000 + 0.5) / 10 if correct + wrong else 0)
    result["paperSlug"] = a.get("paper_slug")
    if kind == "dpp":
        result["date"] = str(a["date"]) if a.get("date") else None
    else:
        subjects: dict = {}
        for q in a["questions"]:
            name = q.get("subject_name") or ""
            if q.get("is_scored") is False or not name:
                continue
            row = subjects.setdefault(name, {"name": name, "got": 0, "max": 0})
            row["got"] += q.get("marks_awarded") or 0
            row["max"] += q.get("marks") or 0
        result["subjects"] = [{**r, "got": _number(r["got"]), "max": _number(r["max"])} for r in subjects.values()]
        result["notCounted"] = a.get("not_counted") or 0
    return APIResponse(message="OK", data=result)


# ---------- home ----------

def _number(n) -> str:
    n = float(n or 0)
    return str(int(n)) if n.is_integer() else f"{round(n, 2):g}"


def _band(score, max_score) -> str:
    if not max_score:
        return "none"
    pct = score / max_score * 100
    return "bad" if pct < 60 else "warn" if pct < 80 else "ok"


def _type_label(test_type) -> str:
    t = (test_type or "").lower()
    if t == "course" or t.startswith("full"):
        return "Full Mock"
    for prefix, label in (("subject", "Subject"), ("chapter", "Chapter"), ("topic", "Topic"),
                          ("previous year", "PYQ"), ("daily practice", "DPP")):
        if t.startswith(prefix):
            return label
    return test_type or "Test"


def _title(name: str) -> str:
    stripped = re.sub(r"^\s*(?:(?:full(?:\s+mock)?|subject|chapter|topic)\s+(?:test|quiz)|test)\s*[-–—:]\s*", "",
                      name or "", flags=re.IGNORECASE).strip()
    return stripped or name


def _duration(seconds) -> str | None:
    if seconds is None:
        return None
    total = max(0, round(seconds))
    h, m, s = total // 3600, total % 3600 // 60, total % 60
    return f"{h}h {m}m" if h else f"{m}m {s}s"


def _ms(value) -> int:
    if not value:
        return 0
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return int(value.timestamp() * 1000)


def _iso(value) -> str:
    return value if isinstance(value, str) else value.isoformat()


def _practice_name(a: dict, kind: str) -> str:
    if kind == "pyq":
        attempt = f" · Attempt {a['attempt_no']}" if (a.get("attempt_no") or 0) > 1 else ""
        return f"{a.get('paper_title') or 'Paper'}{attempt}"
    return f"Daily Practice - {a['subject_name']}" if a.get("subject_name") else "Daily Practice"


def _card(attempt_id, kind, name, test_type, submitted_at, seconds, correct, wrong, skipped, score, max_score) -> dict:
    text = _number(score)
    return {
        "id": attempt_id, "kind": kind, "title": _title(name), "typeLabel": _type_label(test_type).upper(),
        "submittedAt": _iso(submitted_at), "duration": _duration(seconds),
        "correct": correct, "wrong": wrong, "skipped": skipped,
        "score": text, "max": _number(max_score), "band": _band(score or 0, max_score),
        "scoreSize": 11 if len(text) > 6 else 13 if len(text) > 4 else 16,
    }


async def _recent(user: dict) -> list:
    history = await test_attempts.get_attempt_history(
        test_source=None, test_type=None, test_id=None, skip=0, limit=5, current_user=user)
    cards = [_card(a["attempt_id"], None, a["test_name"], a["test_type"], a["submitted_at"], a["time_taken_seconds"],
                   a["correct_count"] + (a["partial_count"] or 0), a["wrong_count"], a["unanswered"],
                   a["score"], a["max_score"]) for a in history["data"]]
    practice = []
    pyq_done = await pyq.list_attempts(status_filter="submitted", paper_slug=None, skip=0, limit=5, current_user=user)
    dpp_done = await dpp.list_attempts(status_filter="submitted", skip=0, limit=5, current_user=user)
    for kind, result, label in (("pyq", pyq_done, "Previous Year Paper"), ("dpp", dpp_done, "Daily Practice")):
        practice += [_card(a["attempt_id"], kind, _practice_name(a, kind), label, a.get("submitted_at") or a["started_at"],
                           a.get("time_spent_sec"), a.get("correct_count") or 0, a.get("wrong_count") or 0,
                           a.get("unanswered") or 0, a.get("score") or 0, a.get("max_score") or 0)
                     for a in result["data"]]
    return sorted(cards + practice, key=lambda c: _ms(c["submittedAt"]), reverse=True)[:5]


async def _open_practice(user: dict) -> dict:
    found = []
    pyq_open = await pyq.list_attempts(status_filter="in_progress", paper_slug=None, skip=0, limit=20, current_user=user)
    dpp_open = await dpp.list_attempts(status_filter="in_progress", skip=0, limit=20, current_user=user)
    for kind, result in (("pyq", pyq_open), ("dpp", dpp_open)):
        found += [(kind, a) for a in result["data"] if (a.get("remaining_seconds") or 0) > 0]
    if not found:
        return {"count": 0, "latest": None}
    kind, a = max(found, key=lambda item: _ms(item[1]["started_at"]))
    return {"count": len(found), "latest": {
        "kind": kind, "attemptId": a["attempt_id"], "startedAt": _ms(a["started_at"]),
        "title": (a.get("paper_title") or "Paper") if kind == "pyq" else f"Daily Practice - {a.get('subject_name') or ''}",
        "answered": a["answered_count"], "total": a["total_questions"],
    }}


async def _daily(user: dict) -> dict | None:
    sets = (await dpp.get_today(current_user=user))["data"]["sets"]
    if not sets:
        return None
    going = next((s for s in sets if s["status"] == "in_progress"), None)
    return {
        "count": len(sets), "questions": sets[0]["question_count"],
        "done": sum(s["status"] == "submitted" for s in sets),
        "resumeSubject": (going.get("subject_name") or "") if going else None,
    }


async def _papers(user: dict) -> dict | None:
    papers = (await pyq.list_papers(current_user=user))["data"]
    if not papers:
        return None
    years = [p["year"] for p in papers]
    return {"count": len(papers), "from": min(years), "to": max(years)}


@router.get("/screens/home/data", response_model=APIResponse[Dict[str, Any]])
async def home_data(user: dict = Depends(get_current_active_user)):
    streak = (await dpp.get_streak(current_user=user))["data"]
    letters = "MTWTFSS"
    streak["week"] = [{**day, "letter": letters[i % 7]} for i, day in enumerate(streak["week"])]
    return APIResponse(message="OK", data={
        "recent": await _recent(user), "openPractice": await _open_practice(user),
        "daily": await _daily(user), "papers": await _papers(user), "streak": streak,
    })
