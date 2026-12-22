"""Take the ready-made (predefined) tests out of an app's database. Reversible: the collection is RENAMED, never dropped.

  MONGODB_URL=... DATABASE_NAME=... python scripts/remove_ready_made.py            # dry run: counts and what would happen
  MONGODB_URL=... DATABASE_NAME=... python scripts/remove_ready_made.py --apply    # renames predefined_tests -> predefined_tests_removed_<date>
  MONGODB_URL=... DATABASE_NAME=... python scripts/remove_ready_made.py --restore  # renames it back

Needs a fresh manual backup first (owner rule). Past attempts keep their own copy of the test name and answers, so history and review still
work; only an unfinished attempt that was started from a ready-made test can no longer be resumed (the dry run lists how many exist).
The app no longer shows the Ready-made tab, and the list endpoint answers an empty list once the collection is gone.
"""
import os
import sys
from datetime import datetime

from pymongo import MongoClient

db = MongoClient(os.environ["MONGODB_URL"], serverSelectionTimeoutMS=8000)[os.environ["DATABASE_NAME"]]
name = os.environ["DATABASE_NAME"]
names = db.list_collection_names()
removed = sorted(n for n in names if n.startswith("predefined_tests_removed_"))

if "--restore" in sys.argv:
    if not removed:
        sys.exit("nothing to restore")
    if "predefined_tests" in names:
        sys.exit("predefined_tests already exists, not overwriting")
    db[removed[-1]].rename("predefined_tests")
    print(f"{name}: restored {removed[-1]} -> predefined_tests")
    sys.exit(0)

total = db.predefined_tests.count_documents({}) if "predefined_tests" in names else 0
attempts = db.test_attempts.count_documents({"test_source": "predefined"})
print(f"database {name}: predefined_tests={total}, submitted attempts on them={attempts}")
print("  (their results stay in the attempts; review and history are unaffected)")
if "--apply" not in sys.argv:
    print("dry run: nothing changed. Re-run with --apply after a fresh backup.")
    sys.exit(0)
if total == 0:
    sys.exit("no predefined_tests collection, nothing to do")
target = f"predefined_tests_removed_{datetime.utcnow():%Y%m%d}"
db.predefined_tests.rename(target)
print(f"renamed predefined_tests -> {target}")
