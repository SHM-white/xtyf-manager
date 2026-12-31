"""Read-only audit and CSV export for the SQLite task graph."""

from __future__ import annotations

import csv
import sqlite3
from collections import Counter, deque
from contextlib import closing
from datetime import date, datetime
from io import StringIO

from modules.csv_security import safe_csv_cell
from modules.task_validation import validate_dates

_CLOSED_STATUSES = ("已完成", "done", "cancelled", "已取消")
_FINDING_FIELDS = ("code", "severity", "task_id", "message")


def audit_task_graph(
    conn: sqlite3.Connection, *, reference_date: date | str | None = None
) -> dict:
    """Audit live tasks against a date (local today by default).

    The dependency count includes every stored row. Only edges between live
    tasks affect the sort and critical path. Overdue counts use stored owners.
    """
    if reference_date is None:
        reference_date = date.today()
    elif isinstance(reference_date, str):
        reference_date = date.fromisoformat(reference_date)
    elif isinstance(reference_date, datetime):
        reference_date = reference_date.date()

    with closing(conn.cursor()) as cursor:
        cursor.row_factory = None
        tasks = cursor.execute(
            "SELECT id, parent_id, start_date, due_date, status, owner "
            "FROM tasks WHERE deleted_at IS NULL ORDER BY id"
        ).fetchall()
        dependencies = cursor.execute(
            "SELECT task_id, predecessor_id FROM task_dependencies "
            "ORDER BY task_id, predecessor_id"
        ).fetchall()

    findings = []
    overdue_by_owner = Counter()
    indegree = {task[0]: 0 for task in tasks}
    successors = {task_id: [] for task_id in indegree}

    def add_finding(code, severity, task_id, message):
        findings.append(
            {"code": code, "severity": severity, "task_id": task_id, "message": message}
        )

    for task_id, parent_id, start_date, due_date, status, owner in tasks:
        if parent_id is not None and parent_id not in indegree:
            add_finding(
                "ORPHAN_PARENT", "error", task_id, f"Parent {parent_id} is missing or deleted."
            )
        date_error = validate_dates(start_date, due_date)
        if date_error:
            add_finding("INVALID_DATE_RANGE", "error", task_id, date_error)
        if status in _CLOSED_STATUSES or not isinstance(due_date, str) or not due_date.strip():
            continue
        try:
            due = datetime.strptime(due_date.strip(), "%Y-%m-%d").date()
        except ValueError:
            continue
        if due < reference_date:
            overdue_by_owner[owner] += 1
            add_finding(
                "OVERDUE_TASK", "warning", task_id, f"Task was due on {due.isoformat()}."
            )

    for task_id, predecessor_id in dependencies:
        if task_id not in indegree:
            continue
        if predecessor_id not in indegree:
            add_finding(
                "DELETED_PREDECESSOR",
                "warning",
                task_id,
                f"Predecessor {predecessor_id} is missing or deleted.",
            )
            continue
        if task_id == predecessor_id:
            add_finding("SELF_DEPENDENCY", "error", task_id, "Task depends on itself.")
        successors[predecessor_id].append(task_id)
        indegree[task_id] += 1

    ready = deque(task_id for task_id, degree in indegree.items() if degree == 0)
    topological_order = []
    path_lengths = dict.fromkeys(indegree, 1)
    path_predecessors = {}
    while ready:
        task_id = ready.popleft()
        topological_order.append(task_id)
        for successor_id in successors[task_id]:
            candidate_length = path_lengths[task_id] + 1
            if candidate_length > path_lengths[successor_id]:
                path_lengths[successor_id] = candidate_length
                path_predecessors[successor_id] = task_id
            indegree[successor_id] -= 1
            if indegree[successor_id] == 0:
                ready.append(successor_id)

    critical_path_ids = []
    if len(topological_order) < len(tasks):
        topological_order.clear()
        for task_id, degree in indegree.items():
            if degree:
                add_finding(
                    "DEPENDENCY_CYCLE",
                    "error",
                    task_id,
                    "Task is in or blocked by a dependency cycle.",
                )
    else:
        task_id = max(path_lengths, key=path_lengths.__getitem__, default=None)
        while task_id is not None:
            critical_path_ids.append(task_id)
            task_id = path_predecessors.get(task_id)
        critical_path_ids.reverse()

    error_count = sum(finding["severity"] == "error" for finding in findings)
    return {
        "ok": error_count == 0,
        "task_count": len(tasks),
        "dependency_count": len(dependencies),
        "error_count": error_count,
        "warning_count": len(findings) - error_count,
        "topological_order": topological_order,
        "critical_path_ids": critical_path_ids,
        "overdue_by_owner": dict(overdue_by_owner),
        "findings": findings,
    }


def export_graph_findings_csv(findings) -> str:
    """Export findings with spreadsheet formula prefixes neutralized."""
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(_FINDING_FIELDS)
    writer.writerows(
        [safe_csv_cell(finding[field]) for field in _FINDING_FIELDS] for finding in findings
    )
    return output.getvalue()
