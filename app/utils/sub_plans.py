"""Subscription plans and prices per tier (pure functions, no database). Shared by the app backends and the partners service.

Tier A: jee-mains, neet, jee-advanced, mht-cet-pcm, mht-cet-pcb. Tier B: mpsc-gs. Tier C: police-bharti, scholarship-4,
scholarship-7, school-1-8. Unknown apps fall back to tier A.
A plan: {id: m1|m3|m6|y1, days, show (crossed-out), sell (web + Play), code (partner code price), premium (Premium partner
pays us), earn (regular partner earns per code sale)}. Only m6 and y1 have code/premium/earn.
Prices are admin settings (`sub_plans`, a json list in each app's database); these tables are only the defaults.
"""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

PLAN_IDS = ("m1", "m3", "m6", "y1")
CODE_PLANS = ("m6", "y1")  # partner codes and Premium seats exist only for these
MONTHS = {"m1": 1, "m3": 3, "m6": 6, "y1": 12}

# Play one-time (consumable) products, the same ids in every app. During the early bird the yearly plan is sold as pro_1y_early.
PRODUCT_IDS = {"m1": "pro_1m", "m3": "pro_3m", "m6": "pro_6m", "y1": "pro_1y"}
EARLY_PRODUCT_ID = "pro_1y_early"

TIER_APPS = {
    "A": ("jee-mains", "neet", "jee-advanced", "mht-cet-pcm", "mht-cet-pcb"),
    "B": ("mpsc-gs",),
    "C": ("police-bharti", "scholarship-4", "scholarship-7", "school-1-8"),
}

DEFAULT_PLANS: Dict[str, List[Dict[str, Any]]] = {
    "A": [
        {"id": "m1", "days": 30, "show": 399, "sell": 249},
        {"id": "m3", "days": 91, "show": 999, "sell": 599},
        {"id": "m6", "days": 182, "show": 1599, "sell": 949, "code": 749, "premium": 549, "earn": 150},
        {"id": "y1", "days": 365, "show": 2499, "sell": 1499, "code": 1199, "premium": 799, "earn": 300},
    ],
    "B": [
        {"id": "m1", "days": 30, "show": 249, "sell": 149},
        {"id": "m3", "days": 91, "show": 699, "sell": 399},
        {"id": "m6", "days": 182, "show": 1099, "sell": 649, "code": 549, "premium": 399, "earn": 115},
        {"id": "y1", "days": 365, "show": 1699, "sell": 999, "code": 799, "premium": 549, "earn": 190},
    ],
    "C": [
        {"id": "m1", "days": 30, "show": 199, "sell": 99},
        {"id": "m3", "days": 91, "show": 449, "sell": 249},
        {"id": "m6", "days": 182, "show": 599, "sell": 349, "code": 299, "premium": 199, "earn": 75},
        {"id": "y1", "days": 365, "show": 899, "sell": 499, "code": 399, "premium": 299, "earn": 75},
    ],
}

DEFAULT_TRIAL_DAYS_EARLY = 10
DEFAULT_TRIAL_DAYS = 5
DEFAULT_EARLY_BIRD_UNTIL = ""  # "" = no early bird


def tier_for(app_for: Optional[str]) -> str:
    for tier, apps in TIER_APPS.items():
        if app_for in apps:
            return tier
    return "A"


def default_plans(app_for: Optional[str]) -> List[Dict[str, Any]]:
    return [dict(p) for p in DEFAULT_PLANS[tier_for(app_for)]]


def _whole(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def merge_plans(setting: Any, app_for: Optional[str]) -> List[Dict[str, Any]]:
    """The `sub_plans` setting laid over the tier defaults, plan by plan. Unknown plan ids and bad numbers are ignored,
    so a broken setting can never make a plan free or remove one. Always returns the 4 plans in the order m1, m3, m6, y1."""
    plans = {p["id"]: p for p in default_plans(app_for)}
    if isinstance(setting, list):
        for item in setting:
            if not isinstance(item, dict) or item.get("id") not in plans:
                continue
            p = plans[item["id"]]
            for k in ("days", "show", "sell", "code", "premium", "earn"):
                if k in ("code", "premium", "earn") and item["id"] not in CODE_PLANS:
                    continue
                v = item.get(k)
                if _whole(v) and (k not in ("days", "sell") or v > 0):
                    p[k] = v
    return [plans[i] for i in PLAN_IDS]


def plan_by_id(plans: List[Dict[str, Any]], plan_id: str) -> Optional[Dict[str, Any]]:
    return next((p for p in plans if p["id"] == plan_id), None)


def parse_until(value: Any) -> Optional[datetime]:
    """An ISO date/time string as naive UTC. A value without a zone is read as IST."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone(timedelta(hours=5, minutes=30)))
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def early_bird_active(until: Any, now: Optional[datetime] = None) -> bool:
    end = parse_until(until)
    return bool(end and (now or datetime.utcnow()) < end)


def sell_price(plan: Dict[str, Any], early: bool) -> int:
    """What a normal buyer pays (web without a code, Play). During the early bird the yearly plan costs its code price."""
    if early and plan["id"] == "y1" and _whole(plan.get("code")) and plan["code"] > 0:
        return plan["code"]
    return plan["sell"]


def product_id(plan: Dict[str, Any], early: bool) -> str:
    if early and plan["id"] == "y1":
        return EARLY_PRODUCT_ID
    return PRODUCT_IDS[plan["id"]]


def apple_product_id(base: str, bundle_id: str) -> str:
    """App Store product ids are unique across the whole Apple developer account, so on iPhone every app's products carry its
    bundle id: com.jsleet.neet.pro_1m. Google Play keeps the plain ids."""
    return f"{bundle_id}.{base}"


def apple_base_product(product: str, bundle_id: str) -> Optional[str]:
    """pro_1m from com.jsleet.neet.pro_1m; None when the id is not one of this app's App Store products."""
    prefix = f"{bundle_id}."
    if not bundle_id or not product.startswith(prefix):
        return None
    base = product[len(prefix):]
    return base if plan_for_product(base) else None


def plan_for_product(product: str) -> Optional[str]:
    if product == EARLY_PRODUCT_ID:
        return "y1"
    return next((pid for pid, prod in PRODUCT_IDS.items() if prod == product), None)


def per_month(price: int, plan_id: str) -> int:
    return int(round(price / MONTHS[plan_id]))


def public_plans(plans: List[Dict[str, Any]], early: bool) -> List[Dict[str, Any]]:
    """The plan list the apps and the /join page show (no partner prices)."""
    out = []
    for p in plans:
        sell = sell_price(p, early)
        out.append({"id": p["id"], "days": p["days"], "show": p["show"], "sell": sell, "per_month": per_month(sell, p["id"]),
                    "product_id": product_id(p, early)})
    return out
