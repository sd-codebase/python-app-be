"""Copy the older per-app values into the settings (collection `feature_flags`). Safe to run again.

  MONGODB_URL=... DATABASE_NAME=... python scripts/migrate_settings.py          # dry run, prints what it would add
  MONGODB_URL=... DATABASE_NAME=... python scripts/migrate_settings.py --apply  # writes missing settings only

Never overwrites a setting that already exists, never touches the old documents (they stay as the fallback and for rollback).
Mapping: app_metadata.ads_disabled -> flag ads_disabled; app_metadata.ads_cooling_period_minutes -> int ads_cooling_period_minutes;
app_metadata.examYear -> int exam_year; offer_banner.enabled -> flag offer_banner_enabled; code default -> int max_unfinished_tests (5).
"""
import os
import sys
from datetime import datetime

from pymongo import MongoClient

apply = "--apply" in sys.argv
db = MongoClient(os.environ["MONGODB_URL"], serverSelectionTimeoutMS=8000)[os.environ["DATABASE_NAME"]]
meta = db.app_metadata.find_one({}) or {}
banner = db.offer_banner.find_one({"_id": "banner"}) or {}
now = datetime.utcnow()

wanted = [
    {"key": "ads_disabled", "type": "bool", "enabled": bool(meta.get("ads_disabled", False))},
    {"key": "ads_cooling_period_minutes", "type": "int", "value": int(meta.get("ads_cooling_period_minutes", 10))},
    {"key": "offer_banner_enabled", "type": "bool", "enabled": bool(banner.get("enabled", True))},
    {"key": "max_unfinished_tests", "type": "int", "value": 5},
]
if isinstance(meta.get("examYear"), int):
    wanted.append({"key": "exam_year", "type": "int", "value": meta["examYear"]})

print(f"database {os.environ['DATABASE_NAME']} ({'APPLY' if apply else 'dry run'})")
for doc in wanted:
    if db.feature_flags.find_one({"key": doc["key"]}):
        print(f"  keep   {doc['key']} (already exists)")
        continue
    print(f"  {'add ' if apply else 'would add'} {doc['key']} = {doc.get('value', doc.get('enabled'))}")
    if apply:
        db.feature_flags.insert_one({**doc, "overrides": [] if doc["type"] != "bool" else [], "updated_by": "migration", "updated_at": now})
