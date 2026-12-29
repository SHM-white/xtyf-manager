"""Read-only checks for member rosters and task ownership."""

import csv
from collections import Counter, defaultdict
from io import StringIO

from .csv_security import safe_csv_cell


_CLOSED_STATUSES = ("已完成", "done", "cancelled", "已取消")
_CSV_FIELDS = ("code", "severity", "member_id", "message")


def _trimmed(value):
    return "" if value is None else str(value).strip()


def audit_members(members, tasks=None):
    """Return findings and counts for member and task dictionaries.

    Roles are counted across the roster. The open-task rollup includes only
    roster members with open tasks. Tasks with no owner ID are unassigned.
    """
    findings = []

    def add_finding(code, severity, member_id, message):
        findings.append({"code": code, "severity": severity, "member_id": member_id,
                         "message": message})

    member_ids = {member.get("id") for member in members}
    open_tasks = Counter()
    for task in tasks or ():
        owner_id = task.get("owner_id")
        if owner_id is None or task.get("status") in _CLOSED_STATUSES:
            continue
        if owner_id in member_ids:
            open_tasks[owner_id] += 1
        else:
            task_id = task.get("id")
            label = "Open task" if task_id is None else f"Open task {task_id!r}"
            add_finding("UNKNOWN_OWNER_TASK", "warning", owner_id,
                        f"{label} references an owner outside the roster.")

    active_count = 0
    role_counts = Counter()
    email_members = defaultdict(list)
    for member in members:
        member_id = member.get("id")
        email = _trimmed(member.get("email"))
        if email:
            email_members[email.casefold()].append(member_id)
            if "." not in email.partition("@")[2]:
                add_finding("INVALID_EMAIL", "warning", member_id,
                            "Email must contain @ and a dot in the domain.")

        role = _trimmed(member.get("role"))
        if role:
            role_counts[role] += 1
        if member.get("is_active", 1) != 0 and not member.get("deleted_at"):
            active_count += 1
            for field, value in (("name", _trimmed(member.get("name"))), ("role", role)):
                if not value:
                    add_finding("MISSING_PROFILE_FIELD", "warning", member_id,
                                f"Active member is missing {field}.")
        elif open_tasks[member_id]:
            add_finding("INACTIVE_WITH_OPEN_TASKS", "warning", member_id,
                        f"Inactive member owns {open_tasks[member_id]} open task(s).")

    error_count = 0
    for owners in email_members.values():
        if len(owners) > 1:
            error_count += len(owners)
            for member_id in owners:
                add_finding("DUPLICATE_EMAIL", "error", member_id,
                            "Email is shared by multiple members.")

    return {
        "findings": findings,
        "active_count": active_count,
        "inactive_count": len(members) - active_count,
        "role_counts": dict(role_counts),
        "open_tasks_by_member": dict(open_tasks),
        "error_count": error_count,
        "ok": error_count == 0,
    }


def export_member_findings_csv(findings) -> str:
    """Serialize findings while neutralizing spreadsheet formula prefixes."""
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(_CSV_FIELDS)
    for finding in findings:
        writer.writerow(safe_csv_cell(finding[field]) for field in _CSV_FIELDS)
    return output.getvalue()
