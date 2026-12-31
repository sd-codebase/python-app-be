"""Default plan prices per tier (same numbers as SPEC §1 / app/utils/sub_plans.py on the app backend).

A copy, on purpose, so this branch does not clash with feat/subscriptions; to be merged into one module later.
`code` = price with a partner code, `premium` = what a Premium partner pays us, `earn` = regular partner's earning.
"""
import copy

TIER_PLANS = {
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

# app_for -> (tier, seat id prefix)
APPS = {
    "jee-mains": ("A", "JEEM"),
    "neet": ("A", "NEET"),
    "jee-advanced": ("A", "JEEA"),
    "mht-cet-pcm": ("A", "PCM"),
    "mht-cet-pcb": ("A", "PCB"),
    "mpsc-gs": ("B", "MPSC"),
    "police-bharti": ("C", "POLICE"),
    "scholarship-4": ("C", "STD4"),
    "scholarship-7": ("C", "STD7"),
    "school-1-8": ("C", "STD18"),
}

CODE_PERIODS = ("m6", "y1")


def tier_of(app_for: str) -> str:
    return APPS[app_for][0]


def plans_for(app_for: str) -> list:
    return copy.deepcopy(TIER_PLANS[tier_of(app_for)])


def plan(app_for: str, plan_id: str, plans: list = None):
    """One plan of the app; `plans` = the app backend's current (admin-edited) list, if it sent one."""
    for p in plans or plans_for(app_for):
        if p.get("id") == plan_id:
            return p
    return None
