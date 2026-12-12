"""The few aggregation stages the routes use. $match runs in the database; the rest here,
on only the fields the pipeline mentions."""
from app.pg.query import order_by


def referenced_fields(pipeline) -> set:
    found = set()

    def walk(value):
        if isinstance(value, str) and value.startswith("$") and not value.startswith("$_id"):
            found.add(value[1:].split(".")[0])
        elif isinstance(value, dict):
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)

    for stage in pipeline:
        walk(stage.get("$group", {}))
        for field in stage.get("$sort", {}):
            found.add(field.split(".")[0])
    return found


def _value(expr, doc):
    if isinstance(expr, str) and expr.startswith("$"):
        for part in expr[1:].split("."):
            doc = doc.get(part) if isinstance(doc, dict) else None
        return doc
    if isinstance(expr, dict):
        if "$cond" in expr:
            test, yes, no = expr["$cond"]
            return _value(yes if _value(test, doc) else no, doc)
        if "$eq" in expr:
            a, b = expr["$eq"]
            return _value(a, doc) == _value(b, doc)
        if "$in" in expr:
            a, b = expr["$in"]
            return _value(a, doc) in _value(b, doc)
        return {k: _value(v, doc) for k, v in expr.items()}
    return expr


def _group(spec, docs):
    groups: dict = {}
    for doc in docs:
        key = _value(spec["_id"], doc)
        groups.setdefault(repr(key), (key, []))[1].append(doc)
    out = []
    for key, members in groups.values():
        row = {"_id": key}
        for name, accumulator in spec.items():
            if name == "_id":
                continue
            (op, expr), = accumulator.items()
            values = [_value(expr, d) for d in members]
            present = [v for v in values if v is not None]
            if op == "$sum":
                row[name] = sum(v for v in present if isinstance(v, (int, float)))
            elif op == "$min":
                row[name] = min(present, default=None)
            elif op == "$max":
                row[name] = max(present, default=None)
            elif op == "$first":
                row[name] = values[0]
            elif op == "$last":
                row[name] = values[-1]
            elif op == "$push":
                row[name] = values
            elif op == "$addToSet":
                unique = []
                for v in values:
                    if v not in unique:
                        unique.append(v)
                row[name] = unique
            else:
                raise ValueError(f"Unsupported accumulator: {op}")
        out.append(row)
    return out


def run(stages, docs):
    for stage in stages:
        (name, spec), = stage.items()
        if name == "$sort":
            # stable sort, applied from the last key to the first; missing values are lowest
            for field, direction in reversed(list(spec.items())):
                docs = sorted(docs, key=lambda d: (d.get(field) is not None, d.get(field) if d.get(field) is not None else 0),
                              reverse=direction == -1)
        elif name == "$group":
            docs = _group(spec, docs)
        elif name == "$skip":
            docs = docs[spec:]
        elif name == "$limit":
            docs = docs[:spec]
        elif name == "$count":
            docs = [{spec: len(docs)}] if docs else []
        elif name == "$facet":
            docs = [{key: run(sub, docs) for key, sub in spec.items()}]
        else:
            raise ValueError(f"Unsupported stage: {name}")
    return docs


class AggregateCursor:
    def __init__(self, collection, pipeline):
        self.collection, self.pipeline = collection, list(pipeline)

    async def to_list(self, length=None):
        stages = self.pipeline
        match = {}
        if stages and "$match" in stages[0]:
            match, stages = stages[0]["$match"], stages[1:]
        fields = referenced_fields(stages)
        projection = {"_id": 0, **{f: 1 for f in fields}} if fields else None
        docs = await self.collection.find(match, projection).to_list(length=None)
        result = run(stages, docs)
        return result[:length] if length else result

    async def __aiter__(self):
        for row in await self.to_list():
            yield row
