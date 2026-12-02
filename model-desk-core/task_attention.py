"""What needs the operator's attention, derived only from recorded evidence.

The list is a projection over the task records the panel already reads; it adds
no new storage and never guesses.  A task qualifies when one of these holds:

* a tool guard denial was recorded (``desktop_execution_proof.denial`` or the
  live ``desktop_live.guard_denial``),
* the execution result is unknown,
* the task finished but independent acceptance has not happened yet,
* the desktop bridge reports an approval the operator still has to answer.

Repeated evidence for the same guard collapses into one item with a count, so
polling the same denial three times shows one row.
"""

import feedback_receipt

GUARD = "guard_denial"
UNKNOWN = "execution_unknown"
REVIEW = "awaiting_review"
APPROVAL = "approval_waiting"
RECEIPT = "correction_unread"

_LABELS = {
    GUARD: "工具被拦截",
    UNKNOWN: "执行结果未知",
    REVIEW: "待独立验收",
    APPROVAL: "等待审批",
    RECEIPT: "纠正未读到",
}


def _dict(value):
    return value if isinstance(value, dict) else {}


def guard_evidence(task):
    """Every recorded guard denial, newest last, without duplicates.

    ``desktop_execution_proof.denial`` is what historical tasks carry; the live
    field arrives first while a task is still running.  The same tool and reason
    seen again is the same denial, not a new one.
    """
    rows = []
    for source in (_dict(task.get("desktop_live")).get("guard_denial"),
                   _dict(task.get("desktop_execution_proof")).get("denial")):
        if not isinstance(source, dict):
            continue
        tool = source.get("tool") if isinstance(source.get("tool"), str) else ""
        reason = source.get("reason") if isinstance(source.get("reason"), str) else ""
        if not tool and not reason:
            continue
        key = (tool.strip(), reason.strip())
        if any(row["key"] == key for row in rows):
            continue
        rows.append({"key": key, "tool": tool, "reason": reason})
    return rows


def _accepted(task):
    """Mirror of the panel's ``taskAccepted``; never trusts cached review_state."""
    result = _dict(task.get("execution_result"))
    if result.get("schema_version") == 1 and result.get("review"):
        return result["review"].get("accepted") is True
    if "controller_finalization" in task:
        finalization = _dict(result.get("controller_finalization"))
        if finalization:
            if finalization.get("state") != "settled":
                return False
        else:
            controller = _dict(task.get("controller_finalization"))
            if controller.get("schema") != 1 or controller.get("state") != "settled":
                return False
    review = _dict(task.get("review"))
    return review.get("state") in ("accepted", "final_accepted") \
        and review.get("acceptance_valid") is not False


def _execution_unknown(task):
    result = _dict(task.get("execution_result"))
    for stage in _dict(result.get("stages")).values():
        if isinstance(stage, dict) and stage.get("state") == "unknown":
            return True
    return _dict(task.get("execution_evidence")).get("outcome_unknown") is True


def _approval_waiting(task):
    approval = _dict(task.get("desktop_live")).get("approval_asked")
    if not isinstance(approval, dict):
        return None
    decided = _dict(task.get("desktop_live")).get("approval_decided")
    if isinstance(decided, dict) and decided.get("request_id") == approval.get("request_id"):
        return None
    if task.get("status") not in ("running", "queued", "recovery_pending"):
        return None
    return approval


def _awaiting_review(task):
    """True only when the operator still owes a decision on the outcome.

    A finished task whose review already reached a terminal verdict is not
    pending: ``blocked`` and ``executor_failed`` are conclusions, not open work,
    and listing them would bury the tasks that genuinely need a look.
    """
    review = _dict(task.get("review"))
    state = review.get("state")
    if state in ("accepted", "final_accepted", "blocked", "executor_failed"):
        return False
    if state == "returned":
        # Sent back for rework and not dispatched again: still waiting on a call.
        return review.get("rework_dispatched") is not True
    return task.get("status") in ("completed", "failed", "cancelled")


def pending_for(task):
    """Items needing attention for one task; empty when nothing qualifies."""
    items = []
    guards = guard_evidence(task)
    if guards:
        first = guards[0]
        detail = " · ".join(part for part in (first["tool"], first["reason"]) if part)
        items.append({
            "kind": GUARD, "label": _LABELS[GUARD], "count": len(guards),
            "detail": detail, "tool": first["tool"], "reason": first["reason"],
        })
    if _execution_unknown(task):
        items.append({"kind": UNKNOWN, "label": _LABELS[UNKNOWN], "count": 1,
                      "detail": "执行结果未能核实，需要人工确认"})
    approval = _approval_waiting(task)
    if approval:
        items.append({"kind": APPROVAL, "label": _LABELS[APPROVAL], "count": 1,
                      "detail": str(approval.get("tool") or approval.get("reason") or "等待操作")})
    unread = feedback_receipt.pending(task)
    if unread:
        items.append({"kind": RECEIPT, "label": _LABELS[RECEIPT], "count": len(unread),
                      "detail": unread[-1].get("text", "")[:120]})
    if _awaiting_review(task) and not _accepted(task):
        items.append({"kind": REVIEW, "label": _LABELS[REVIEW], "count": 1,
                      "detail": "任务已结束，尚未通过独立验收"})
    return items


def project(tasks):
    """Pending projection for a task list, keyed by task id."""
    rows = {}
    for task in tasks or []:
        if not isinstance(task, dict) or not task.get("id"):
            continue
        items = pending_for(task)
        if items:
            rows[task["id"]] = {"items": items, "count": sum(i["count"] for i in items)}
    return rows
