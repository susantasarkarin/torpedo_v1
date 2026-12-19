"""Tiny in-memory stand-in for the pymongo calls the platform_core modules use.
Supports equality, $in, $ne, $gte, $nin, $and, $nor, $regex, dotted keys,
$set/$inc/$addToSet updates, upsert (a second doc with the same _id raises
DuplicateKeyError), find().sort().skip().limit(), count_documents and a
$match/$group aggregate."""
import copy
import re

from bson import ObjectId
from pymongo.errors import DuplicateKeyError


def _get(doc, dotted):
    cur = doc
    for p in dotted.split("."):
        if not isinstance(cur, dict) or p not in cur:
            return None
        cur = cur[p]
    return cur


def _match(doc, q):
    for k, cond in (q or {}).items():
        if k == "$or":
            if not any(_match(doc, sub) for sub in cond):
                return False
            continue
        if k == "$and":
            if not all(_match(doc, sub) for sub in cond):
                return False
            continue
        if k == "$nor":
            if any(_match(doc, sub) for sub in cond):
                return False
            continue
        v = _get(doc, k)
        if isinstance(cond, dict) and any(c.startswith("$") for c in cond):
            for op, arg in cond.items():
                got = v if isinstance(v, list) else [v]  # Mongo: an array matches when any element does
                if op == "$in" and not any(x in arg for x in got):
                    return False
                if op == "$nin" and any(x in arg for x in got):
                    return False
                if op == "$regex" and not any(isinstance(x, str) and re.search(
                        arg, x, re.I if "i" in cond.get("$options", "") else 0) for x in got):
                    return False
                if op == "$ne" and v == arg:
                    return False
                if op == "$gte" and (v is None or v < arg):
                    return False
                if op == "$gt" and (v is None or v <= arg):
                    return False
                if op == "$lt" and (v is None or v >= arg):
                    return False
                if op == "$lte" and (v is None or v > arg):
                    return False
                if op == "$exists" and (v is not None) != arg:
                    return False
        elif isinstance(v, list) and not isinstance(cond, list):
            if cond not in v:                  # Mongo: equality on an array field matches any element
                return False
        elif v != cond:
            return False
    return True


class _Cursor(list):
    def sort(self, key, direction=None):
        if isinstance(key, list):
            key, direction = key[0]
        return _Cursor(sorted(self, key=lambda d: (_get(d, key) is None, _get(d, key)), reverse=(direction == -1)))

    def limit(self, n):
        return _Cursor(self[:n])

    def skip(self, n):
        return _Cursor(self[n:])


class _Res:
    def __init__(self, i=None, matched=0, upserted=None):
        self.inserted_id = i
        self.matched_count = matched
        self.modified_count = matched
        self.upserted_id = upserted


class FakeCollection:
    def __init__(self):
        self.docs = []

    def insert_one(self, doc):
        doc = copy.deepcopy(doc)
        doc.setdefault("_id", ObjectId())
        self.docs.append(doc)
        return _Res(doc["_id"])

    def find_one(self, q=None, projection=None, sort=None):
        for d in self.find(q):
            return d
        return None

    def find(self, q=None, projection=None):
        return _Cursor(copy.deepcopy(d) for d in self.docs if _match(d, q))

    def create_index(self, *a, **kw):
        pass

    def count_documents(self, q, **kw):
        return sum(1 for d in self.docs if _match(d, q))

    def update_many(self, q, upd):
        n = 0
        for d in self.docs:
            if _match(d, q):
                n += 1
                for k, v in (upd.get("$set") or {}).items():
                    self._set_path(d, k, v)
                for k in (upd.get("$unset") or {}):
                    self._unset_path(d, k)
                for k, v in (upd.get("$addToSet") or {}).items():
                    if v not in d.setdefault(k, []):
                        d[k].append(v)
        return _Res(matched=n)

    def bulk_write(self, ops, ordered=True):
        for op in ops:
            if hasattr(op, "_filter"):
                self.update_one(op._filter, dict(op._doc), upsert=bool(getattr(op, "_upsert", False)))
            else:
                self.insert_one(op._doc)

    def delete_one(self, q):
        for i, d in enumerate(self.docs):
            if _match(d, q):
                del self.docs[i]
                return

    def delete_many(self, q):
        keep = [d for d in self.docs if not _match(d, q)]
        n = len(self.docs) - len(keep)
        self.docs[:] = keep
        return type("DeleteResult", (), {"deleted_count": n})()

    @staticmethod
    def _set_path(d, dotted, v):
        parts = dotted.split(".")
        for p in parts[:-1]:
            d = d.setdefault(p, {})
        d[parts[-1]] = v

    @staticmethod
    def _unset_path(d, dotted):
        parts = dotted.split(".")
        for p in parts[:-1]:
            d = d.get(p) if isinstance(d, dict) else None
            if d is None:
                return
        if isinstance(d, dict):
            d.pop(parts[-1], None)

    def update_one(self, q, upd, upsert=False):
        for d in self.docs:
            if _match(d, q):
                for k, v in (upd.get("$set") or {}).items():
                    self._set_path(d, k, v)
                for k in (upd.get("$unset") or {}):
                    self._unset_path(d, k)
                for k, v in (upd.get("$inc") or {}).items():
                    d[k] = d.get(k, 0) + v
                for k, v in (upd.get("$push") or {}).items():
                    d.setdefault(k, []).append(v)
                for k, v in (upd.get("$addToSet") or {}).items():
                    if v not in d.setdefault(k, []):
                        d[k].append(v)
                return _Res(matched=1)
        if upsert:
            base = {k: v for k, v in q.items() if not isinstance(v, (dict, list))}
            if "_id" in base and any(d.get("_id") == base["_id"] for d in self.docs):
                raise DuplicateKeyError("E11000 duplicate key")
            base.update(upd.get("$setOnInsert") or {})
            for k, v in (upd.get("$set") or {}).items():
                self._set_path(base, k, v)
            for k, v in (upd.get("$inc") or {}).items():
                base[k] = base.get(k, 0) + v
            for k, v in (upd.get("$addToSet") or {}).items():
                base[k] = [v]
            return _Res(upserted=self.insert_one(base).inserted_id)
        return _Res()

    def aggregate(self, pipeline, **_kw):
        docs = list(self.docs)
        for stage in pipeline:
            if "$match" in stage:
                docs = [d for d in docs if _match(d, stage["$match"])]
            elif "$group" in stage:
                g = stage["$group"]
                key_field = g["_id"].lstrip("$")
                groups = {}
                for d in docs:
                    k = _get(d, key_field)
                    row = groups.setdefault(k, {"_id": k})
                    for out, spec in g.items():
                        if out == "_id":
                            continue
                        if "$sum" in spec:
                            row[out] = row.get(out, 0) + (spec["$sum"] if isinstance(spec["$sum"], int) else 0)
                        if "$min" in spec:
                            v = _get(d, spec["$min"].lstrip("$"))
                            row[out] = v if out not in row else min(row[out], v)
                docs = list(groups.values())
        return docs


class FakeDB(dict):
    def __missing__(self, name):
        self[name] = FakeCollection()
        return self[name]
