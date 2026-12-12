"""Keep a copy of the user data in the throwaway Mongo, so an old-side and a new-side web test
run start from exactly the same state.

    python tools/snapshot.py save|restore
"""
import sys

from pymongo import MongoClient

from app.pg.apps import APPS
from app.tools.import_content import USER_COLLECTIONS

EXTRA = ["generated_tests", "predefined_tests", "offer_banner", "dpp_sets", "app_metadata"]


def copy(source, target):
    target.drop()
    docs = list(source.find())
    if docs:
        target.insert_many(docs)


def main(action):
    mongo = MongoClient("mongodb://refmongo:27017")
    for app_id in APPS:
        live, kept = mongo[app_id], mongo[f"snap-{app_id}"]
        for name in dict.fromkeys([*USER_COLLECTIONS, *EXTRA]):
            if action == "save":
                copy(live[name], kept[name])
                if name == "generated_tests":
                    kept[name].delete_many({})  # unfinished tests would hit the 3-test limit
            elif action == "restore":
                # keep the collection (and its indexes); replace only the documents
                live[name].delete_many({})
                docs = list(kept[name].find())
                if docs:
                    live[name].insert_many(docs)
    print(action, "done")


main(sys.argv[1])
