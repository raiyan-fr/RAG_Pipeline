# app/services/testers.py
#
# Why (R-H72, audit guide G10): the owner's and team's test phones, QA scripts (qa-*),
# panel previews (panel-preview-*) and the before/after eval (eval17-*) chat through the
# same engine as real people and inflated every number. One list for every reader:
# runtime_config/test_accounts {uids: [...], prefixes: [...]} in this DB. The server's
# morning mails read the same doc. Chat itself never reads it: test accounts get the
# same replies as everyone.
from __future__ import annotations

COLLECTION, DOC = "runtime_config", "test_accounts"

Accounts = tuple[set[str], tuple[str, ...]]


async def load(db) -> Accounts:
    """(uids, uid prefixes) to leave out. No doc or a failed read = nobody left out."""
    try:
        snap = await db.collection(COLLECTION).document(DOC).get()
    except Exception:  # noqa: BLE001 — a missing list must not stop a report
        return set(), ()
    d = (snap.to_dict() or {}) if snap.exists else {}
    return {u for u in d.get("uids") or [] if u}, tuple(p for p in d.get("prefixes") or [] if p)


def is_test(uid: str | None, accounts: Accounts) -> bool:
    uids, prefixes = accounts
    return bool(uid) and (uid in uids or uid.startswith(prefixes))
