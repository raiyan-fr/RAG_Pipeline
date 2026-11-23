"""Test accounts are left out of every number (R-H72, audit guide G10).

Why: the owner's and team's test phones, QA scripts (qa-*), panel previews (panel-preview-*)
and the before/after eval (eval17-*) chat through the same engine as real people; 2 of the
first 3 "verified" Ambe Maa verse turns were ours.

Contract (app/services/testers.py):
- load(db) -> (uids, prefixes) from runtime_config/test_accounts (fields `uids`, `prefixes`).
  No doc, or a failed read = nobody left out (today's behaviour).
- is_test(uid, accounts): a listed uid, or one starting with a listed prefix.
"""
from __future__ import annotations

import asyncio

import pytest

ACC = ({"f2lUffG8-owner-test-phone"}, ("qa-", "eval17-", "panel-preview-"))


@pytest.fixture
def ta():
    from app.services import testers
    return testers


class _Snap:
    def __init__(self, data):
        self.exists = data is not None
        self._data = data

    def to_dict(self):
        return self._data


class _DB:
    def __init__(self, docs, fail=False):
        self.docs, self.fail, self.path = docs, fail, None

    def collection(self, name):
        db = self

        class _Coll:
            def document(self, doc_id):
                class _Doc:
                    async def get(self):
                        db.path = f"{name}/{doc_id}"
                        if db.fail:
                            raise RuntimeError("firestore down")
                        return _Snap(db.docs.get(f"{name}/{doc_id}"))
                return _Doc()
        return _Coll()


def test_a_listed_uid_or_prefix_is_a_test_account(ta):
    assert ta.is_test("f2lUffG8-owner-test-phone", ACC)
    assert ta.is_test("qa-b3-20261121-k1", ACC)
    assert ta.is_test("eval17-c-kali-p3", ACC)
    assert ta.is_test("panel-preview-raju", ACC)
    assert not ta.is_test("aBcD1234realperson", ACC)
    assert not ta.is_test(None, ACC) and not ta.is_test("", ACC)
    assert not ta.is_test("qa-x", (set(), ()))


def test_the_list_is_read_from_runtime_config_test_accounts(ta):
    db = _DB({"runtime_config/test_accounts": {"uids": ["f2lUffG8-owner-test-phone"],
                                                "prefixes": ["qa-", "eval17-", "panel-preview-"]}})
    assert asyncio.run(ta.load(db)) == ACC
    assert db.path == "runtime_config/test_accounts"


def test_no_list_or_a_failed_read_leaves_nobody_out(ta):
    assert asyncio.run(ta.load(_DB({}))) == (set(), ())
    assert asyncio.run(ta.load(_DB({}, fail=True))) == (set(), ())
