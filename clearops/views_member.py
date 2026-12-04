# -*- coding: utf-8 -*-
"""ClearOps — team member workspace: my dashboard (13), my tasks (14),
department tasks read-only (15)."""
from flask import Blueprint, render_template, request, redirect, url_for, g, flash
from .db import q
from .auth import login_required
from . import core
from .core import t, ROLE_MEMBER, member_department

bp = Blueprint('member', __name__, url_prefix='/me')

MY_TASK_FILTER = """EXISTS (SELECT 1 FROM task_assignments x
  WHERE x.task_id=tk.id AND x.unassigned_at IS NULL AND x.company_membership_id=?)"""


def _my_tasks(extra='', args=()):
    return core.tasks_where(g.company['id'],
                            MY_TASK_FILTER + ((' AND ' + extra) if extra else ''),
                            (g.membership['id'],) + tuple(args))


@bp.route('/')
@login_required(role=ROLE_MEMBER)
def dashboard():
    current = _my_tasks("tk.status IN ('IN_PROGRESS','BLOCKED','PENDING_APPROVAL','NEW')")
    counts = {
        'current': len(current),
        'upcoming': len([x for x in current if x['status'] == 'NEW']),
        'overdue': len([x for x in current if core.is_overdue(x)]),
        'pending': len([x for x in current if x['status'] == 'PENDING_APPROVAL']),
    }
    blockers = {r['task_id']: r for r in q(
        """SELECT b.task_id, b.description FROM task_blockers b
           JOIN tasks tk ON tk.id = b.task_id
           WHERE b.status IN ('OPEN','ESCALATED') AND tk.company_id=?""",
        (g.company['id'],))}
    att_counts = {r['task_id']: r['n'] for r in q(
        """SELECT task_id, COUNT(*) AS n FROM task_attachments
           WHERE deleted_at IS NULL GROUP BY task_id""")}
    reviewers = {}
    dept = member_department(g.membership['id'])
    mgr = core.manager_of(dept['id']) if dept else None
    return render_template('dashboard_member.html', tasks=current[:6], counts=counts,
                           blockers=blockers, att_counts=att_counts, manager=mgr)


@bp.route('/tasks')
@login_required(role=ROLE_MEMBER)
def my_tasks():
    tab = request.args.get('tab', 'current')
    if tab == 'upcoming':
        rows = _my_tasks("tk.status='NEW'")
    elif tab == 'overdue':
        rows = [x for x in _my_tasks("tk.status != 'COMPLETED'") if core.is_overdue(x)]
    elif tab == 'pending':
        rows = _my_tasks("tk.status='PENDING_APPROVAL'")
    elif tab == 'completed':
        rows = _my_tasks("tk.status='COMPLETED'")
    else:
        tab = 'current'
        rows = _my_tasks("tk.status IN ('NEW','IN_PROGRESS','BLOCKED','PENDING_APPROVAL')")
    return render_template('my_tasks.html', tasks=rows, tab=tab)


@bp.route('/department-tasks')
@login_required(role=ROLE_MEMBER)
def dept_tasks_ro():
    """FR-TASK-11: read-only, not a single action button, own department only."""
    dept = member_department(g.membership['id'])
    if not dept:
        flash(t('not_allowed'))
        return redirect(url_for('member.dashboard'))
    tasks = core.tasks_where(g.company['id'], 'tk.department_id=?', (dept['id'],))
    return render_template('dept_tasks_ro.html', dept=dept, tasks=tasks)
