"""Translate the Mongo-style filters, sorts and updates the routes use into SQL.

Only the operators this code base uses are supported; anything else raises, so a new query
form fails loudly instead of returning the wrong rows.
"""
import copy
import re

from app.pg.codec import dumps, encode_datetime
from datetime import datetime

_FIELD = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")


class Params:
    def __init__(self):
        self.values: list = []

    def add(self, value) -> str:
        self.values.append(value)
        return f"${len(self.values)}"


def _check(field: str) -> str:
    if not _FIELD.match(field):
        raise ValueError(f"Unsupported field name: {field!r}")
    return field


def _json_path(field: str) -> str:
    parts = _check(field).split(".")
    if len(parts) == 1:
        return f"doc->'{parts[0]}'"
    return "doc #> '{%s}'" % ",".join(parts)


class Columns(dict):
    """field name -> real column (text/bool) for tables that expose columns beside doc."""


def _is_missing_or_null(expr: str) -> str:
    return f"({expr} IS NULL OR {expr} = 'null'::jsonb)"


def _scalar(value):
    if isinstance(value, datetime):
        return encode_datetime(value)
    return value


def _is_date(expr: str) -> str:
    return f"starts_with({expr} #>> '{{}}', chr(1) || 'D')"


def _type_rank(expr: str) -> str:
    """Mongo's order between types: null, number, text, object, array, true/false, date."""
    return (f"CASE jsonb_typeof({expr}) WHEN 'number' THEN 1 "
            f"WHEN 'string' THEN CASE WHEN {_is_date(expr)} THEN 6 ELSE 2 END "
            "WHEN 'object' THEN 3 WHEN 'array' THEN 4 WHEN 'boolean' THEN 5 ELSE 0 END")


def _column_condition(column: str, kind: str, op: str, value, params: Params) -> str:
    if op == "$eq":
        return f"{column} IS NULL" if value is None else f"{column} = {params.add(value)}"
    if op == "$ne":
        return f"{column} IS NOT NULL" if value is None else f"{column} IS DISTINCT FROM {params.add(value)}"
    if op in ("$in", "$nin"):
        items = [v for v in value if v is not None]
        cond = f"{column} = ANY({params.add(items)}::{kind}[])"
        if len(items) != len(value):
            cond = f"({cond} OR {column} IS NULL)"
        return cond if op == "$in" else f"NOT COALESCE({cond}, FALSE)"
    raise ValueError(f"Unsupported operator on column {column}: {op}")


def _condition(field: str, op: str, value, options: str, params: Params, columns: Columns) -> str:
    if field in columns:
        column, kind = columns[field]
        return _column_condition(column, kind, op, value, params)

    expr = _json_path(field)
    if op == "$eq":
        if value is None:
            return _is_missing_or_null(expr)
        return f"{expr} = {params.add(dumps(value))}::jsonb"
    if op == "$ne":
        if value is None:
            return f"NOT {_is_missing_or_null(expr)}"
        return f"{expr} IS DISTINCT FROM {params.add(dumps(value))}::jsonb"
    if op in ("$in", "$nin"):
        values = list(value)
        items = [dumps(v) for v in values if v is not None]
        cond = f"COALESCE({expr} = ANY({params.add(items)}::text[]::jsonb[]), FALSE)"
        if len(items) != len(values):
            cond = f"({cond} OR {_is_missing_or_null(expr)})"
        return cond if op == "$in" else f"NOT {cond}"
    if op in ("$lt", "$lte", "$gt", "$gte"):
        symbol = {"$lt": "<", "$lte": "<=", "$gt": ">", "$gte": ">="}[op]
        encoded = _scalar(value)
        kind = "string" if isinstance(encoded, str) else "number"
        # Like Mongo, only values of the same type compare (a date never matches a text date)
        same_type = f"jsonb_typeof({expr}) = '{kind}'"
        if kind == "string":
            same_type += f" AND {'' if isinstance(value, datetime) else 'NOT '}{_is_date(expr)}"
        return f"({same_type} AND {expr} {symbol} {params.add(dumps(encoded))}::jsonb)"
    if op == "$regex":
        text = f"({expr}) #>> '{{}}'"
        operator = "~*" if "i" in options else "~"
        return f"COALESCE({text} {operator} {params.add(value)}, FALSE)"
    if op == "$exists":
        return f"{expr} IS {'NOT ' if value else ''}NULL"
    raise ValueError(f"Unsupported operator: {op}")


def where(filter_: dict, params: Params, columns: Columns = Columns()) -> str:
    parts = []
    for key, value in (filter_ or {}).items():
        if key == "$or":
            parts.append("(" + " OR ".join(where(f, params, columns) for f in value) + ")")
        elif key == "$and":
            parts.append("(" + " AND ".join(where(f, params, columns) for f in value) + ")")
        elif isinstance(value, dict) and any(k.startswith("$") for k in value):
            options = value.get("$options", "")
            for op, operand in value.items():
                if op != "$options":
                    parts.append(_condition(key, op, operand, options, params, columns))
        else:
            parts.append(_condition(key, "$eq", value, "", params, columns))
    return "(" + " AND ".join(parts) + ")" if parts else "TRUE"


def order_by(sort: list, columns: Columns = Columns()) -> str:
    terms = []
    for field, direction in sort or []:
        # Mongo sorts a missing field like null: first ascending, last descending
        way = "ASC NULLS FIRST" if direction == 1 else "DESC NULLS LAST"
        if field in columns:
            terms.append(f"{columns[field][0]} {way}")
            continue
        expr = f"COALESCE({_json_path(field)}, 'null'::jsonb)"
        terms += [f"{_type_rank(expr)} {way}", f"{expr} {way}"]
    terms.append("rowid ASC")
    return "ORDER BY " + ", ".join(terms)


def _get_parent(doc: dict, field: str):
    parts = _check(field).split(".")
    for part in parts[:-1]:
        doc = doc.setdefault(part, {})
    return doc, parts[-1]


def apply_update(doc: dict, update: dict, inserting: bool) -> dict:
    new = copy.deepcopy(doc)
    for op, changes in update.items():
        if op == "$setOnInsert" and not inserting:
            continue
        for field, value in changes.items():
            parent, key = _get_parent(new, field)
            if op in ("$set", "$setOnInsert"):
                parent[key] = value
            elif op == "$inc":
                parent[key] = parent.get(key, 0) + value
            elif op == "$push":
                parent[key] = list(parent.get(key) or []) + [value]
            elif op == "$addToSet":
                current = list(parent.get(key) or [])
                if value not in current:
                    current.append(value)
                parent[key] = current
            elif op == "$unset":
                parent.pop(key, None)
            else:
                raise ValueError(f"Unsupported update operator: {op}")
    return new


def equality_fields(filter_: dict) -> dict:
    """Fields an upsert copies from its filter into the new document."""
    doc: dict = {}
    for key, value in (filter_ or {}).items():
        if key.startswith("$") or (isinstance(value, dict) and any(k.startswith("$") for k in value)):
            continue
        parent, last = _get_parent(doc, key)
        parent[last] = value
    return doc


def project(doc: dict, projection) -> dict:
    if not projection:
        return doc
    fields = {k: v for k, v in projection.items() if k != "_id"}
    keep_id = projection.get("_id", 1)
    if any(fields.values()):
        # plain top-level names, the common case: test generation trims hundreds of thousands of records
        if not any("." in f for f in fields):
            out = {f: doc[f] for f in fields if f in doc}
            if keep_id and "_id" in doc:
                out["_id"] = doc["_id"]
            return out
        out: dict = {}
        if keep_id and "_id" in doc:
            out["_id"] = doc["_id"]
        for field in fields:
            _include(doc, out, field.split("."))
        return out
    out = {k: v for k, v in doc.items() if k not in fields}
    if not keep_id:
        out.pop("_id", None)
    return out


def _include(source: dict, target: dict, parts: list) -> None:
    head, rest = parts[0], parts[1:]
    if head not in source:
        return
    value = source[head]
    if not rest:
        target[head] = value
    elif isinstance(value, dict):
        _include(value, target.setdefault(head, {}), rest)
    elif isinstance(value, list):
        items = target.setdefault(head, [{} for _ in value])
        for item, out in zip(value, items):
            if isinstance(item, dict):
                _include(item, out, rest)


def uses_only(projection, filter_, sort, fields) -> bool:
    """True when the wanted, filtered and sorted fields are all among `fields`."""
    wanted = [k for k, v in (projection or {}).items() if k != "_id" and v]
    if not wanted:
        return False

    def names(f):
        for key, value in (f or {}).items():
            if key in ("$or", "$and"):
                for part in value:
                    yield from names(part)
            else:
                yield key

    return all(n in fields for n in [*wanted, *names(filter_), *(f for f, _ in sort or [])])


def select_expression(projection) -> str:
    """For a plain "only these fields" projection, fetch just those keys from the database."""
    fields = [k for k, v in (projection or {}).items() if k != "_id" and v]
    if not fields or any("." in f for f in fields):
        return "doc::text"
    if projection.get("_id", 1):
        fields.append("_id")
    parts = [f"CASE WHEN doc ? '{_check(f)}' THEN jsonb_build_object('{f}', doc->'{f}') ELSE '{{}}'::jsonb END"
             for f in fields]
    return "(" + " || ".join(parts) + ")::text"
