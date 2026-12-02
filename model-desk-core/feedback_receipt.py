"""Per-correction receipts stored on the owning workbench task.

Each correction (a piece of feedback sent to a running DSH desktop attempt)
advances through three independent states:

``delivered``  the bridge confirmed the message was accepted
``consumed``   the same attempt and turn emitted a matching feedback/consumed
``verified``   separate evidence checked this correction's own effect

The three are kept separate on purpose.  A task that failed while a correction
was read must show both facts; completion of the task never marks a correction
verified, and neither does the model saying it changed something.
"""

import hashlib
import re
import time

import model_registry as registry

FIELD = "corrections"
MAX_RECEIPTS = 40

DELIVERED = "delivered"
DELIVERED_UNCONFIRMED = "delivered_unconfirmed"
CONSUMED = "consumed"
VERIFIED = "verified"

_STATES = (DELIVERED, DELIVERED_UNCONFIRMED, CONSUMED, VERIFIED)
# A later record may only move a receipt forward.  ``delivered_unconfirmed`` is
# the weakest state: a bridge timeout said nothing about whether it arrived, so
# a real ``delivered`` from the retry must be allowed to replace it.
_RANK = {DELIVERED_UNCONFIRMED: 0, DELIVERED: 1, CONSUMED: 2, VERIFIED: 3}


def receipt_id(task_id, desktop_attempt_id, turn, request_id):
    """Stable identity for one correction within one desktop attempt."""
    seed = "\x1f".join(str(part or "") for part in
                       (task_id, desktop_attempt_id, turn, request_id))
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]


def _clean_text(value, limit):
    return value[:limit] if isinstance(value, str) else ""


def build(task_id, desktop_attempt_id, turn, request_id, text, *, state,
          now=None):
    """One receipt record; unknown inputs stay empty rather than guessed."""
    return {
        "id": receipt_id(task_id, desktop_attempt_id, turn, request_id),
        "task_id": _clean_text(task_id, 80),
        "desktop_attempt_id": _clean_text(desktop_attempt_id, 120),
        "turn": turn if isinstance(turn, int) and not isinstance(turn, bool) else None,
        "request_id": _clean_text(request_id, 120),
        "text": _clean_text(text, 2000),
        "state": state if state in _STATES else DELIVERED_UNCONFIRMED,
        "delivered_at": None,
        "consumed_at": None,
        "verified_at": None,
        "verified_by": None,
    }


def _timestamp(now=None):
    return now or time.strftime("%Y-%m-%dT%H:%M:%S%z")


def merge(existing, incoming, *, now=None):
    """Merge one incoming receipt into the stored list.

    A duplicate arrival keeps a single row.  State only moves forward, so a late
    delivery record can never push a consumed receipt back to delivered.
    """
    rows = [dict(row) for row in (existing or []) if isinstance(row, dict) and row.get("id")]
    stamp = _timestamp(now)
    by_id = {row["id"]: row for row in rows}
    key = incoming.get("id")
    if not key:
        return rows
    current = by_id.get(key)
    if current is None:
        if incoming.get("state") == DELIVERED:
            incoming["delivered_at"] = incoming.get("delivered_at") or stamp
        elif incoming.get("state") == CONSUMED:
            incoming["consumed_at"] = incoming.get("consumed_at") or stamp
        elif incoming.get("state") == VERIFIED:
            incoming["verified_at"] = incoming.get("verified_at") or stamp
        rows.append(incoming)
        return rows[-MAX_RECEIPTS:]
    before = _RANK.get(current.get("state"), -1)
    after = _RANK.get(incoming.get("state"), -1)
    # Text and turn/attempt identity are only filled in, never replaced, so a
    # terse consumed event cannot blank the text a delivered record carried.
    for field in ("text", "request_id", "desktop_attempt_id", "turn"):
        if not current.get(field) and incoming.get(field):
            current[field] = incoming[field]
    if after <= before:
        return rows
    current["state"] = incoming["state"]
    if after == _RANK[DELIVERED]:
        current["delivered_at"] = current.get("delivered_at") or stamp
    elif after == _RANK[CONSUMED]:
        current["consumed_at"] = current.get("consumed_at") or stamp
    elif after == _RANK[VERIFIED]:
        current["verified_at"] = current.get("verified_at") or stamp
        current["verified_by"] = incoming.get("verified_by")
    return rows


def record(run, incoming, *, now=None):
    """Persist one receipt through the task's own lock."""
    task = registry.read_task(run)
    merged = merge(task.get(FIELD), incoming, now=now)
    registry.patch_task(run, **{FIELD: merged})
    return merged


def mark_consumed(run, *, desktop_attempt_id, turn, request_id, now=None):
    """Advance the receipt matching this attempt and turn to consumed."""
    task = registry.read_task(run)
    rows = task.get(FIELD) or []
    stamp = _timestamp(now)
    changed = []
    hit = False
    for row in rows:
        row = dict(row)
        if (row.get("request_id") == request_id
                and row.get("turn") == turn
                and row.get("desktop_attempt_id") == desktop_attempt_id):
            hit = True
            if _RANK.get(row.get("state"), -1) < _RANK[CONSUMED]:
                row["state"] = CONSUMED
                row["consumed_at"] = row.get("consumed_at") or stamp
        changed.append(row)
    if hit:
        registry.patch_task(run, **{FIELD: changed})
    return hit


def pending(task):
    """Receipts that still need a look: delivered but never read back."""
    rows = task.get(FIELD) or []
    return [row for row in rows
            if row.get("state") in (DELIVERED, DELIVERED_UNCONFIRMED)]


def view(task):
    """Public projection; order is stored order, which is send order."""
    rows = task.get(FIELD) or []
    return [{key: row.get(key) for key in
             ("id", "turn", "request_id", "text", "state",
              "delivered_at", "consumed_at", "verified_at", "verified_by")}
            for row in rows if isinstance(row, dict)]
