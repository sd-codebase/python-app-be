from app.routes.chapters import chapter_list_query


def test_school_list_hides_chapters_without_chapter_test():
    q = chapter_list_query(None, None, school=True, for_study=False)
    assert q["study_material_only"] == {"$ne": True} and q["skip_chapter_test"] == {"$ne": True}
    assert q["is_active"] == {"$ne": False}


def test_for_study_keeps_them_but_still_hides_inactive():
    q = chapter_list_query("s1", None, school=True, for_study=True)
    assert "study_material_only" not in q and "skip_chapter_test" not in q
    assert q == {"subject_id": "s1", "is_active": {"$ne": False}}


def test_other_apps_unchanged():
    assert chapter_list_query(None, None, school=False, for_study=False) == {"is_active": {"$ne": False}}
    assert chapter_list_query(None, True, school=False, for_study=True) == {"is_active": True}
