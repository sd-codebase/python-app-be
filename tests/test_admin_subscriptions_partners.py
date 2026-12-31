import asyncio
import os
import re
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException

os.environ.setdefault("ADMIN_MONGODB_URL", "mongodb://localhost:1")
os.environ.setdefault("ADMIN_JWT_SECRET", "t" * 40)

from app.admin import partners as PT  # noqa: E402
from app.admin import subscriptions as S  # noqa: E402

SESSION = {"admin_id": "adm1"}
run = asyncio.run


# ---------- a small in-memory stand-in for the Motor collections used ----------

def _ok(value, cond):
    if isinstance(cond, dict) and any(k.startswith("$") for k in cond):
        for op, arg in cond.items():
            if op == "$in" and value not in arg:
                return False
            if op == "$ne" and value == arg:
                return False
            if op == "$regex" and not (isinstance(value, str) and re.search(arg, value, re.I if "i" in cond.get("$options", "") else 0)):
                return False
        return True
    return value == cond


def match(d, q):
    for k, v in (q or {}).items():
        if k == "$or":
            if not any(match(d, one) for one in v):
                return False
        elif not _ok(d.get(k), v):
            return False
    return True


class Result:
    def __init__(self, n):
        self.matched_count = self.modified_count = n


class Cursor:
    def __init__(self, docs):
        self.docs = docs

    def sort(self, key, direction=None):
        keys = key if isinstance(key, list) else [(key, direction or 1)]
        for k, d in reversed(keys):
            self.docs.sort(key=lambda x: (x.get(k) is None, x.get(k) or 0), reverse=d == -1)
        return self

    def skip(self, n):
        self.docs = self.docs[n:]
        return self

    def limit(self, n):
        self.docs = self.docs[:n]
        return self

    def __aiter__(self):
        self._it = iter(self.docs)
        return self

    async def __anext__(self):
        try:
            return next(self._it)
        except StopIteration:
            raise StopAsyncIteration

    async def to_list(self, n):
        return self.docs[:n]


class Coll:
    def __init__(self, docs=None):
        self.docs = [dict(d) for d in (docs or [])]

    def find(self, q=None, proj=None):
        return Cursor([dict(d) for d in self.docs if match(d, q)])

    async def find_one(self, q, proj=None):
        d = next((d for d in self.docs if match(d, q)), None)
        return dict(d) if d else None

    async def count_documents(self, q):
        return sum(1 for d in self.docs if match(d, q))

    async def insert_one(self, d):
        self.docs.append(dict(d))

    async def insert_many(self, docs, ordered=True):
        self.docs += [dict(d) for d in docs]

    async def create_index(self, *a, **k):
        return None

    def _apply(self, d, upd):
        d.update(upd.get("$set", {}))
        for k, v in upd.get("$push", {}).items():
            d.setdefault(k, []).append(v)
        for k in upd.get("$unset", {}):
            d.pop(k, None)

    async def update_one(self, q, upd, upsert=False):
        d = next((d for d in self.docs if match(d, q)), None)
        if d is None and upsert:
            d = {k: v for k, v in q.items() if not k.startswith("$")}
            d.update(upd.get("$setOnInsert", {}))
            self.docs.append(d)
        if d is None:
            return Result(0)
        self._apply(d, upd)
        return Result(1)

    async def update_many(self, q, upd):
        hits = [d for d in self.docs if match(d, q)]
        for d in hits:
            self._apply(d, upd)
        return Result(len(hits))


class DB:
    def __getattr__(self, name):
        coll = Coll()
        setattr(self, name, coll)
        return coll


@pytest.fixture
def audits(monkeypatch):
    rows = []

    async def audit(*a, **k):
        rows.append((a, k))

    monkeypatch.setattr(S, "audit", audit)
    monkeypatch.setattr(PT, "audit", audit)
    return rows


@pytest.fixture
def appdb(monkeypatch):
    db = DB()
    monkeypatch.setattr(S, "any_app_db", lambda app: db)
    monkeypatch.setattr(S, "any_edit_db", lambda app: db)
    return db


@pytest.fixture
def pdb(monkeypatch):
    db = DB()
    monkeypatch.setattr(PT, "partners_db", lambda: db)
    return db


# ---------- plans and prices ----------

def test_defaults_per_tier_for_all_10_apps(appdb):
    rows = run(S.all_plans())["data"]
    assert len(rows) == 10
    by = {r["app"]: r for r in rows}
    assert by["neet"]["tier"] == "A" and by["mpsc"]["tier"] == "B" and by["std4"]["tier"] == "C"
    y1 = next(p for p in by["mpsc"]["plans"] if p["id"] == "y1")
    assert (y1["sell"], y1["code"], y1["premium"], y1["earn"]) == (999, 799, 549, 190)
    assert by["neet"]["trial_days_early"] == 10 and by["neet"]["trial_days"] == 5 and by["neet"]["early_bird_until"] == ""
    assert all(by["neet"]["is_default"].values())


def test_save_plans_writes_typed_settings_and_audit(appdb, audits):
    plans = [dict(p) for p in S.DEFAULT_PLANS["A"]]
    plans[0]["sell"] = 199
    body = S.PlansBody(plans=plans, trial_days_early=7, trial_days=3, early_bird_until="2027-01-20")
    out = run(S.save_plans("neet", body, None, SESSION))["data"]
    assert out["plans"][0]["sell"] == 199 and out["trial_days"] == 3 and out["early_bird_until"] == "2027-01-20"
    docs = {d["key"]: d for d in appdb.feature_flags.docs}
    assert docs["sub_plans"]["type"] == "json" and docs["sub_trial_days"]["type"] == "int" and docs["sub_early_bird_until"]["type"] == "string"
    assert docs["sub_plans"]["enabled"] is True
    assert audits[0][0][0] == "sub_plans_saved" and audits[0][1]["old"]["plans"][0]["sell"] == 249


@pytest.mark.parametrize("change", [
    lambda p: p.pop(),                                   # only 3 plans
    lambda p: p[0].update(id="m2"),                      # wrong id
    lambda p: p[1].update(sell=0),                       # price 0
    lambda p: p[1].update(sell="599"),                   # not a number
    lambda p: p[1].update(show=100),                     # show below sell
    lambda p: p[2].pop("code"),                          # m6 needs code price
    lambda p: p[3].update(code=1600),                    # code above sell
    lambda p: p[3].update(premium=1300),                 # premium above code
    lambda p: p[3].update(earn=500),                     # earn above code - premium
    lambda p: p[0].update(days=0),
])
def test_bad_plans_are_refused(change):
    plans = [dict(p) for p in S.DEFAULT_PLANS["A"]]
    change(plans)
    with pytest.raises(HTTPException) as e:
        S.valid_plans(plans)
    assert e.value.status_code == 400


def test_plan_extras_are_dropped_and_m1_has_no_code():
    plans = [dict(p) for p in S.DEFAULT_PLANS["C"]]
    plans[0]["code"] = 50
    plans[0]["junk"] = 1
    out = S.valid_plans(plans)
    assert out[0] == {"id": "m1", "days": 30, "show": 199, "sell": 99}


def test_early_bird_date_check():
    assert S.valid_date("") == "" and S.valid_date(" 2027-01-20 ") == "2027-01-20"
    assert S.valid_date("2027-01-20T18:30:00Z") == "2027-01-20T18:30:00Z"
    for bad in ("20/01/2027", "tomorrow", "2027-13-01"):
        with pytest.raises(HTTPException):
            S.valid_date(bad)


def test_unknown_app_is_refused(appdb):
    with pytest.raises(HTTPException) as e:
        run(S.one_plans("nope"))
    assert e.value.status_code == 404


def test_bad_saved_setting_falls_back_to_default(appdb):
    appdb.feature_flags.docs.append({"key": "sub_plans", "type": "json", "value": [{"id": "m1"}]})
    out = run(S.one_plans("policebharti"))["data"]
    assert out["plans"] == S.DEFAULT_PLANS["C"] and out["is_default"]["plans"] is True


# ---------- user Pro ----------

def test_add_days_from_now_then_extends_from_pro_until(appdb, audits):
    appdb.users.docs.append({"id": "u1", "full_name": "A"})
    out = run(S.add_days("neet", "u1", S.AddDays(days=30, reason="support gift"), None, SESSION))["data"]
    assert out["pro"] is True
    first = appdb.users.docs[0]["pro_until"]
    assert timedelta(days=29, hours=23) < first - datetime.utcnow() <= timedelta(days=30)
    run(S.add_days("neet", "u1", S.AddDays(days=10, reason="again"), None, SESSION))
    assert appdb.users.docs[0]["pro_until"] == first + timedelta(days=10)
    rows = appdb.subscriptions.docs
    assert [r["source"] for r in rows] == ["admin", "admin"] and rows[1]["plan_id"] == "admin" and rows[1]["start"] == first
    assert rows[0]["by"] == "adm1" and rows[0]["reason"] == "support gift" and rows[0]["status"] == "active"
    assert rows[0]["txn_id"] == "admin-" + rows[0]["id"] and rows[0]["end"] == first
    assert appdb.users.docs[0]["sub_applied"] == [rows[0]["id"], rows[1]["id"]]
    assert [a[0][0] for a in audits] == ["pro_days_added", "pro_days_added"]


def test_end_pro_sets_now_and_writes_a_row(appdb, audits):
    appdb.users.docs.append({"id": "u1", "pro_until": datetime.utcnow() + timedelta(days=5, hours=2)})
    out = run(S.end_pro("neet", "u1", S.Reason(reason="refund done"), None, SESSION))["data"]
    assert out["pro"] is False and appdb.users.docs[0]["pro_until"] <= datetime.utcnow()
    row = appdb.subscriptions.docs[0]
    assert row["source"] == "admin" and row["days"] == -6 and row["action"] == "end" and row["status"] == "active"
    assert row["start"] == row["end"] == appdb.users.docs[0]["pro_until"] and row["txn_id"].startswith("admin-")
    assert audits[0][0][0] == "pro_ended"
    with pytest.raises(HTTPException) as e:  # not Pro any more
        run(S.end_pro("neet", "u1", S.Reason(reason="again"), None, SESSION))
    assert e.value.status_code == 400
    assert appdb.subscriptions.docs[-1]["status"] == "cancelled"  # the refused try is not shown as history
    assert len(run(S.pro_status("neet", "u1"))["data"]["history"]) == 1


def test_std18_user_pro_belongs_to_the_account(appdb, audits):
    appdb.users.docs += [{"id": "acc"}, {"id": "kid", "account_id": "acc"}]
    out = run(S.add_days("std18", "kid", S.AddDays(days=5, reason="support"), None, SESSION))["data"]
    assert out["pro"] is True and out["account_id"] == "acc"
    assert "pro_until" in appdb.users.docs[0] and "pro_until" not in appdb.users.docs[1]
    assert appdb.subscriptions.docs[0]["user_id"] == "acc"


def test_pro_status_and_history_newest_first(appdb):
    t = datetime(2027, 1, 4)
    appdb.users.docs.append({"id": "u1", "pro_until": datetime(2020, 1, 1), "trial_used_at": t})
    appdb.subscriptions.docs += [{"user_id": "u1", "plan_id": "trial", "status": "active", "created_at": t},
                                 {"user_id": "u1", "plan_id": "y1", "status": "active", "created_at": t + timedelta(days=10)},
                                 {"user_id": "u1", "plan_id": "m1", "status": "pending", "created_at": t},
                                 {"user_id": "u2", "plan_id": "m1", "status": "active", "created_at": t}]
    out = run(S.pro_status("std18", "u1"))["data"]
    assert out["pro"] is False and [h["plan_id"] for h in out["history"]] == ["y1", "trial"] and out["trial_used_at"].startswith("2027-01-04")
    with pytest.raises(HTTPException):
        run(S.pro_status("neet", "missing"))


def test_offer_reset_removes_the_dismissal(appdb, audits):
    appdb.users.docs.append({"id": "u1", "offer_dismissed_at": datetime(2027, 1, 2)})
    run(S.reset_offer("neet", "u1", None, SESSION))
    assert "offer_dismissed_at" not in appdb.users.docs[0] and audits[0][0][0] == "pro_offer_reset"


def test_missing_write_permission_gives_a_clear_message(appdb, audits):
    from pymongo.errors import OperationFailure
    appdb.users.docs.append({"id": "u1"})

    async def refuse(*a, **k):
        raise OperationFailure("not authorized", code=13)

    appdb.subscriptions.insert_one = refuse
    with pytest.raises(HTTPException) as e:
        run(S.add_days("neet", "u1", S.AddDays(days=3, reason="test"), None, SESSION))
    assert e.value.status_code == 503 and "permission" in e.value.detail and not audits


# ---------- partners ----------

def seed(pdb):
    pdb.partners.docs += [
        {"id": "p1", "name": "Rahul Patil", "phone": "9712345621", "type": "partner", "premium_status": "requested", "status": "on", "created_at": datetime(2027, 1, 3)},
        {"id": "p2", "name": "Kavita Joshi", "phone": "9812345602", "type": "premium", "premium_status": "approved", "status": "on", "created_at": datetime(2027, 1, 2)},
    ]
    pdb.partner_codes.docs += [{"code": "RAHUL1Y", "partner_id": "p1", "period": "y1", "status": "on"},
                               {"code": "RAHUL6M", "partner_id": "p1", "period": "m6", "status": "on"}]
    pdb.partner_sales.docs += [
        {"payment_id": "pay_1", "partner_id": "p1", "app_for": "neet", "plan_id": "y1", "code": "RAHUL1Y", "price": 1199, "earn": 300, "settled": False, "created_at": datetime(2027, 1, 12)},
        {"payment_id": "pay_2", "partner_id": "p1", "app_for": "mpsc-gs", "plan_id": "y1", "code": "RAHUL1Y", "price": 799, "earn": 190, "settled": False, "created_at": datetime(2027, 1, 11)},
        {"payment_id": "pay_3", "partner_id": "p2", "app_for": "neet", "plan_id": "m6", "code": "KAVITA", "price": 749, "earn": 150, "settled": True, "created_at": datetime(2027, 1, 10)},
    ]


def test_list_partners_with_counts_and_masked_phones(pdb):
    seed(pdb)
    out = run(PT.list_partners(search="", type=None, premium_status=None, status=None, show_phones=False))["data"]
    p1 = next(p for p in out["items"] if p["id"] == "p1")
    assert (p1["codes"], p1["sales"], p1["earned"], p1["not_settled"]) == (2, 2, 490, 490)
    assert out["premium_requests"] == 1 and "9712345621" not in str(out)
    found = run(PT.list_partners(search="kavita", type=None, premium_status=None, status=None, show_phones=True))["data"]["items"]
    assert [p["id"] for p in found] == ["p2"] and found[0]["phone"] == "9812345602"


def test_approve_and_remove_premium_switch_partner_and_code(pdb, audits):
    seed(pdb)
    run(PT.set_premium("p1", PT.Premium(approve=True), None, SESSION))
    assert pdb.partners.docs[0]["type"] == "premium" and pdb.partners.docs[0]["premium_status"] == "approved"
    run(PT.set_premium("p1", PT.Premium(approve=False), None, SESSION))
    assert pdb.partners.docs[0]["type"] == "partner" and pdb.partners.docs[0]["premium_status"] == "none"
    run(PT.set_partner_status("p1", PT.PartnerStatus(status="off"), None, SESSION))
    assert pdb.partners.docs[0]["status"] == "off"
    pdb.partner_sessions.docs.append({"partner_id": "p1", "revoked": False})
    run(PT.set_partner_status("p1", PT.PartnerStatus(status="off"), None, SESSION))
    assert pdb.partner_sessions.docs[0]["revoked"] is True
    run(PT.set_code_status("rahul1y", PT.CodeStatus(status="off"), None, SESSION))
    assert pdb.partner_codes.docs[0]["status"] == "off" and pdb.partner_codes.docs[0]["admin_off"] is True
    assert [a[0][0] for a in audits] == ["partner_premium", "partner_premium", "partner_status", "partner_status", "partner_code_status"]
    with pytest.raises(HTTPException):
        run(PT.set_partner_status("nobody", PT.PartnerStatus(status="on"), None, SESSION))


def test_seat_batch_makes_unique_random_ids(pdb, audits):
    seed(pdb)
    out = run(PT.create_batch(PT.NewBatch(partner_id="p2", app="neet", plan_id="y1", count=25, amount=19975, payment_ref="UPI 401234567890"), None, SESSION))["data"]
    ids = out["seat_ids"]
    assert len(ids) == len(set(ids)) == 25 and all(re.fullmatch(r"NEET-[A-HJKMNP-Z2-9]{4}-[A-HJKMNP-Z2-9]{4}", i) for i in ids)
    assert len(pdb.seats.docs) == 25 and all(s["status"] == "unused" and s["app_for"] == "neet" and s["batch_id"] == out["id"] for s in pdb.seats.docs)
    assert pdb.seat_batches.docs[0]["amount"] == 19975 and audits[0][0][0] == "seat_batch_created"
    batches = run(PT.list_batches(partner_id="p2", app=None))["data"]
    assert batches[0]["counts"] == {"unused": 25, "used": 0, "cancelled": 0} and batches[0]["app_name"] == "NEET"


def test_seat_prefixes_match_the_partners_service():
    assert PT.SEAT_PREFIX == {"jee-mains": "JEEM", "neet": "NEET", "jee-advanced": "JEEA", "mht-cet-pcm": "PCM", "mht-cet-pcb": "PCB",
                              "mpsc-gs": "MPSC", "police-bharti": "POLICE", "scholarship-4": "STD4", "scholarship-7": "STD7", "school-1-8": "STD18"}
    assert not set("0O1IL") & set(PT.SEAT_CHARS)
    assert re.fullmatch(r"STD18-[A-Z2-9]{4}-[A-Z2-9]{4}", PT.new_seat_id("school-1-8"))


def test_seat_ids_that_already_exist_are_made_again(pdb, audits, monkeypatch):
    seed(pdb)
    pdb.seats.docs.append({"id": "MPSC-AAAA-AAAA", "status": "used"})
    made = iter(["MPSC-AAAA-AAAA", "MPSC-BBBB-BBBB", "MPSC-CCCC-CCCC"])
    monkeypatch.setattr(PT, "new_seat_id", lambda app_for: next(made))
    out = run(PT.create_batch(PT.NewBatch(partner_id="p2", app="mpsc", plan_id="m6", count=2, amount=0, payment_ref="cash"), None, SESSION))["data"]
    assert out["seat_ids"] == ["MPSC-BBBB-BBBB", "MPSC-CCCC-CCCC"]


def test_seats_only_for_premium_partners_and_only_m6_y1(pdb):
    seed(pdb)
    with pytest.raises(HTTPException) as e:
        run(PT.create_batch(PT.NewBatch(partner_id="p1", app="neet", plan_id="y1", count=1, amount=799, payment_ref="ref"), None, SESSION))
    assert "Premium" in e.value.detail
    with pytest.raises(Exception):
        PT.NewBatch(partner_id="p2", app="neet", plan_id="m1", count=1, amount=1, payment_ref="ref")
    with pytest.raises(HTTPException):
        run(PT.create_batch(PT.NewBatch(partner_id="p2", app="nope", plan_id="y1", count=1, amount=1, payment_ref="ref"), None, SESSION))


def test_cancel_unused_seat_only(pdb, audits):
    pdb.seats.docs += [{"id": "NEET-5MNB-X2KD", "status": "unused", "partner_id": "p2"}, {"id": "NEET-7KQ4-M9XP", "status": "used", "partner_id": "p2"}]
    run(PT.cancel_seat("NEET-5MNB-X2KD", None, SESSION))
    assert pdb.seats.docs[0]["status"] == "cancelled"
    with pytest.raises(HTTPException) as e:
        run(PT.cancel_seat("NEET-7KQ4-M9XP", None, SESSION))
    assert e.value.status_code == 409 and pdb.seats.docs[1]["status"] == "used"
    with pytest.raises(HTTPException) as e:
        run(PT.cancel_seat("NEET-5MNB-X2KD", None, SESSION))  # already cancelled
    assert e.value.status_code == 409 and len(audits) == 1


def test_list_seats_filters_and_masks_student_phone(pdb):
    seed(pdb)
    pdb.seats.docs += [{"id": "NEET-7KQ4-M9XP", "partner_id": "p2", "app_for": "neet", "status": "used", "student_name": "Sneha", "student_phone": "9876543210", "created_at": datetime(2027, 1, 5)},
                       {"id": "MPSC-3RTY-7UJK", "partner_id": "p2", "app_for": "mpsc-gs", "status": "cancelled", "created_at": datetime(2027, 1, 5)}]
    out = run(PT.list_seats(batch_id=None, partner_id=None, app="neet", status=None, search="", page=1, size=50, show_phones=False))["data"]
    assert out["total"] == 1 and out["items"][0]["partner_name"] == "Kavita Joshi" and "9876543210" not in str(out)
    out = run(PT.list_seats(batch_id=None, partner_id="p2", app=None, status="cancelled", search="", page=1, size=50, show_phones=False))["data"]
    assert [s["id"] for s in out["items"]] == ["MPSC-3RTY-7UJK"] and out["items"][0]["app_name"] == "MPSC"


def test_sales_totals_and_settle(pdb, audits):
    seed(pdb)
    totals = run(PT.sales_totals())["data"]
    assert totals[0]["partner_id"] == "p1" and (totals[0]["sales"], totals[0]["earned"], totals[0]["not_settled"]) == (2, 490, 490)
    assert totals[1]["not_settled"] == 0 and totals[1]["partner_name"] == "Kavita Joshi"
    open_ = run(PT.list_sales(partner_id="p1", settled=False, page=1, size=50))["data"]
    assert open_["total"] == 2 and open_["items"][0]["payment_id"] == "pay_1" and open_["items"][1]["app_name"] == "MPSC"
    run(PT.settle_one("pay_1", None, SESSION))
    with pytest.raises(HTTPException) as e:
        run(PT.settle_one("pay_1", None, SESSION))
    assert e.value.status_code == 409
    out = run(PT.settle_all("p1", None, SESSION))
    assert out["data"] == {"count": 1, "earned": 190}
    assert all(s["settled"] for s in pdb.partner_sales.docs) and pdb.partner_sales.docs[0]["settled_by"] == "adm1"
    with pytest.raises(HTTPException):
        run(PT.settle_all("p1", None, SESSION))
    assert [a[0][0] for a in audits] == ["partner_sale_settled", "partner_sales_settled_all"]


def test_one_partner_with_codes_and_seat_counts(pdb):
    seed(pdb)
    pdb.seats.docs += [{"id": "A", "partner_id": "p2", "status": "unused"}, {"id": "B", "partner_id": "p2", "status": "used"}]
    out = run(PT.one_partner("p2", show_phones=False))["data"]
    assert out["seats"] == {"unused": 1, "used": 1, "cancelled": 0} and out["codes_list"] == []
    codes = run(PT.list_codes(partner_id=None, search="rahul"))["data"]
    assert [c["code"] for c in codes] == ["RAHUL1Y", "RAHUL6M"] and codes[0]["partner_name"] == "Rahul Patil"


def test_partners_database_name_setting_defaults_to_partners():
    from app.admin.config import settings
    assert settings.admin_partners_database_name == "partners"
