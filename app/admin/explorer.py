"""Every collection of an app, as stored (without secrets)."""
from typing import Optional

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.admin.auth import audit, require_admin_session
from app.admin.db import app_db, heavy
from app.admin.safe import SECRET_KEY, clean

router = APIRouter(prefix="/apps/{app}/collections", tags=["admin-explorer"])


@router.get("", dependencies=[Depends(require_admin_session)])
async def collections(app: str):
    db = app_db(app)
    names = sorted(await db.list_collection_names())
    return {"data": [{"name": n, "count": await db[n].estimated_document_count()} for n in names]}


@router.get("/{name}")
async def documents(app: str, name: str, request: Request, field: Optional[str] = None, value: Optional[str] = None,
                    page: int = Query(1, ge=1, le=5000), size: int = Query(20, ge=1, le=50), show_phones: bool = False, slim: bool = False,
                    session: dict = Depends(require_admin_session)):
    db = app_db(app)
    if name not in await db.list_collection_names():
        raise HTTPException(status_code=404, detail="Unknown collection")
    query = {}
    if field and value is not None:
        # Plain equality only; filtering on a secret field would let its value be guessed
        if field.startswith("$") or ".$" in field or SECRET_KEY.search(field):
            raise HTTPException(status_code=422, detail="This field cannot be filtered")
        options = [value]
        if value.lower() in ("true", "false"):
            options.append(value.lower() == "true")
        if value.lstrip("-").isdigit():
            options.append(int(value))
        if field == "_id" and ObjectId.is_valid(value):
            options.append(ObjectId(value))
        query = {field: {"$in": options}}
    async with heavy:
        total = await db[name].count_documents(query, maxTimeMS=30000) if query else await db[name].estimated_document_count()
        heavy_fields = {"questions": 0, "answers": 0, "results": 0, "question_ids": 0} if slim else None
        docs = await db[name].find(query, heavy_fields).sort("_id", -1).skip((page - 1) * size).limit(size).max_time_ms(30000).to_list(size)
    if show_phones:
        await audit("phones_shown", session["admin_id"], request, app=app, collection=name, page=page)
    return {"data": {"total": total, "items": clean(docs, show_phones)}}
