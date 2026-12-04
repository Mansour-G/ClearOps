# -*- coding: utf-8 -*-
"""ClearOps — shared services: permissions, task lifecycle, notifications,
activity log, dashboard metrics.

Authorization follows the PRD (section 4): every check runs server-side and
combines three dimensions — active company membership, role, and resource
scope (department / assignment). Hiding buttons is UX only.
"""
import json
from flask import g, session
from .db import q, ex, commit, today, now, savepoint, month_start, quarter_start
from .i18n import translate

ROLE_CEO = 'CEO'
ROLE_MGR = 'DEPARTMENT_MANAGER'
ROLE_MEMBER = 'TEAM_MEMBER'

STATUSES = ['NEW', 'IN_PROGRESS', 'BLOCKED', 'PENDING_APPROVAL', 'COMPLETED']
PRIORITIES = ['LOW', 'MEDIUM', 'HIGH', 'URGENT']

# ---------------------------------------------------------------- membership

def mem():
    """Current membership row (set in before_request)."""
    return g.get('membership')


def t(key, **kw):
    return translate(g.get('locale', 'ar'), key, **kw)


def membership_display(mid):
    r = q("""SELECT cm.id, u.full_name, cm.role FROM company_memberships cm
             JOIN users u ON u.id = cm.user_id WHERE cm.id=?""", (mid,), one=True)
    return r


def member_department(membership_id):
    """The single department a membership belongs to (MVP assumption FR-ORG-03)."""
    return q("""SELECT d.* FROM departments d
                JOIN department_memberships dm ON dm.department_id = d.id
                WHERE dm.company_membership_id=? AND dm.status='ACTIVE' AND d.is_active=1""",
             (membership_id,), one=True)


def manager_of(dept_id):
    return q("""SELECT cm.id AS membership_id, u.full_name FROM departments d
                JOIN company_memberships cm ON cm.id = d.manager_membership_id
                JOIN users u ON u.id = cm.user_id
                WHERE d.id=? AND cm.status='ACTIVE'""", (dept_id,), one=True)


def depts_of_manager(membership):
    """Every department managed by this membership, ordered by id. Normally
    one, but nothing stops the CEO assigning the same manager to a second
    department, and the live data turned up exactly that case (2026-12-04)."""
    return q("SELECT * FROM departments WHERE manager_membership_id=? AND is_active=1 ORDER BY id",
             (membership['id'],))


def dept_of_manager(membership):
    """The department this manager is currently working in: his only one, or
    — when he manages more than one — the one chosen in session via the
    department switcher, defaulting to the first. Never use this alone to
    decide whether he may act on a given department: use `is_dept_manager_of`,
    which checks every department he manages, not just this current one."""
    depts = depts_of_manager(membership)
    if not depts:
        return None
    if len(depts) == 1:
        return depts[0]
    chosen = session.get('dept_id')
    for d in depts:
        if d['id'] == chosen:
            return d
    return depts[0]


def dept_members(dept_id, active_only=True):
    cond = "AND cm.status='ACTIVE'" if active_only else ''
    return q(f"""SELECT cm.id AS membership_id, u.full_name, cm.role, cm.status
                 FROM department_memberships dm
                 JOIN company_memberships cm ON cm.id = dm.company_membership_id
                 JOIN users u ON u.id = cm.user_id
                 WHERE dm.department_id=? AND dm.status='ACTIVE' {cond}
                 ORDER BY u.full_name""", (dept_id,))


# ---------------------------------------------------------------------- tasks

TASK_SELECT = """
SELECT tk.*, d.name AS dept_name, p.name AS project_name,
       cu.full_name AS creator_name,
       ta.company_membership_id AS assignee_membership_id,
       au.full_name AS assignee_name
FROM tasks tk
JOIN departments d ON d.id = tk.department_id
LEFT JOIN projects p ON p.id = tk.project_id
LEFT JOIN company_memberships ccm ON ccm.id = tk.created_by_membership_id
LEFT JOIN users cu ON cu.id = ccm.user_id
LEFT JOIN task_assignments ta ON ta.task_id = tk.id AND ta.unassigned_at IS NULL
LEFT JOIN company_memberships acm ON acm.id = ta.company_membership_id
LEFT JOIN users au ON au.id = acm.user_id
"""


def get_task(company_id, task_id, include_deleted=False):
    cond = '' if include_deleted else 'AND tk.deleted_at IS NULL'
    return q(TASK_SELECT + f" WHERE tk.company_id=? AND tk.id=? {cond}",
             (company_id, task_id), one=True)


def tasks_where(company_id, where='', args=(), include_deleted=False):
    cond = '' if include_deleted else 'AND tk.deleted_at IS NULL'
    sql = TASK_SELECT + f" WHERE tk.company_id=? {cond} "
    if where:
        sql += ' AND ' + where
    sql += ' ORDER BY tk.due_date IS NULL, tk.due_date, tk.id DESC'
    return q(sql, (company_id,) + tuple(args))


def overdue_days(task):
    if not task['due_date'] or task['status'] == 'COMPLETED' or task['deleted_at']:
        return 0
    d = (_date(today()) - _date(task['due_date'])).days
    return max(0, d)


def _date(s):
    from datetime import date
    return date.fromisoformat(s[:10])


def is_overdue(task):
    return overdue_days(task) > 0


# ---------------------------------------------------------------- permissions

def can_view_task(membership, task):
    # A manager is checked against every department he manages (2026-12-04),
    # not just `dept_of_manager`'s current pick — see `is_dept_manager_of`.
    if task['company_id'] != membership['company_id']:
        return False
    if membership['role'] == ROLE_CEO:
        return True
    if membership['role'] == ROLE_MGR:
        return is_dept_manager_of(membership, task['department_id'])
    dept = member_department(membership['id'])
    return bool(dept) and dept['id'] == task['department_id']


def can_edit_task(membership, task):
    """Edit details / reassign. CEO: whole company. Manager: his department(s)."""
    if task['company_id'] != membership['company_id'] or task['status'] == 'COMPLETED':
        return False
    if membership['role'] == ROLE_CEO:
        return True
    if membership['role'] == ROLE_MGR:
        return is_dept_manager_of(membership, task['department_id'])
    return False


def can_delete_task(membership, task):
    """Soft delete: CEO anywhere, manager in his department, never completed."""
    return can_edit_task(membership, task) and task['status'] != 'COMPLETED'


def is_task_assignee(membership, task):
    return task['assignee_membership_id'] == membership['id']


def is_dept_manager_of(membership, dept_id):
    """Whether this membership manages the given department — checked
    directly against `departments`, not against `dept_of_manager`'s single
    "current" pick, so a manager of two departments (2026-12-04) keeps his
    authority over both, not only the one he happens to be viewing."""
    if membership['role'] != ROLE_MGR:
        return False
    return q("SELECT 1 FROM departments WHERE id=? AND manager_membership_id=? AND is_active=1",
             (dept_id, membership['id']), one=True) is not None


# ------------------------------------------------------------------ lifecycle
# Allowed transitions per PRD section 5 (COMPLETED is terminal — decision 2).
# who: callables (membership, task) -> bool

def _mgr_or_ceo(m, task):
    return (m['role'] == ROLE_CEO) or is_dept_manager_of(m, task['department_id'])


def _assignee(m, task):
    return is_task_assignee(m, task)


def _mgr_only(m, task):
    return is_dept_manager_of(m, task['department_id'])


def _can_decide(m, task):
    """Approve or return a submission (FR-APR-03/05): the correct department
    manager, but never the task's own assignee. When the manager is himself
    the assignee of a self-assigned task, the CEO decides instead, so the
    task is never stuck with no one able to close it out (added 2026-12-04
    after the user found a department manager locked out of his own task)."""
    if is_dept_manager_of(m, task['department_id']):
        return not is_task_assignee(m, task)
    if m['role'] == ROLE_CEO:
        mgr = manager_of(task['department_id'])
        return bool(mgr) and task['assignee_membership_id'] == mgr['membership_id']
    return False


def can_view_review(membership, task):
    """Who may open the review screen for this task, at any point in its
    history (not only while a submission is pending) — unlike `_can_decide`,
    which governs acting on it."""
    if is_dept_manager_of(membership, task['department_id']):
        return True
    if membership['role'] == ROLE_CEO:
        mgr = manager_of(task['department_id'])
        return bool(mgr) and task['assignee_membership_id'] == mgr['membership_id']
    return False


TRANSITIONS = {
    # A manager or the CEO may only force-start a task that already has an
    # assignee; otherwise it would reach IN_PROGRESS with no one working it,
    # invisible in the "unassigned" filter (fixed 2026-12-04).
    ('NEW', 'IN_PROGRESS'): lambda m, tk: _assignee(m, tk) or (
        bool(tk['assignee_membership_id']) and _mgr_or_ceo(m, tk)),
    ('IN_PROGRESS', 'BLOCKED'): lambda m, tk: _assignee(m, tk) or _mgr_or_ceo(m, tk),
    ('BLOCKED', 'IN_PROGRESS'): lambda m, tk: _resume_allowed(m, tk),
    ('IN_PROGRESS', 'PENDING_APPROVAL'): lambda m, tk: _assignee(m, tk) or _mgr_only(m, tk),
    ('PENDING_APPROVAL', 'COMPLETED'): _can_decide,
    ('PENDING_APPROVAL', 'IN_PROGRESS'): _can_decide,   # return with reason only
}


def _resume_allowed(m, task):
    """BLOCKED -> IN_PROGRESS: manager always; the assignee only while the
    blocker is OPEN (after escalation only the manager resumes — decision 3)."""
    if _mgr_or_ceo(m, task):
        return True
    if _assignee(m, task):
        b = open_blocker(task['id'])
        return bool(b) and b['status'] == 'OPEN'
    return False


def can_transition(membership, task, to_status):
    rule = TRANSITIONS.get((task['status'], to_status))
    if rule is None:
        return False
    return rule(membership, task)


def apply_status(task, to_status, actor, detail=''):
    """Status change + activity log in one transaction (NFR-REL-01)."""
    sets = ['status=?', "updated_at=?"]
    args = [to_status, now()]
    if to_status == 'PENDING_APPROVAL':
        sets.append('submitted_at=?'); args.append(now())
    if to_status == 'COMPLETED':
        sets.append('completed_at=?'); args.append(now())
    args += [task['id']]
    ex(f"UPDATE tasks SET {', '.join(sets)} WHERE id=?", args)
    log('TASK', task['id'], task['title'], 'STATUS_CHANGED',
        detail or f"{t('st_' + task['status'])} ← {t('st_' + to_status)}",
        before={'status': task['status']}, after={'status': to_status})


# ------------------------------------------------------------------- blockers

def open_blocker(task_id):
    return q("""SELECT b.*, u.full_name AS reporter_name FROM task_blockers b
                JOIN company_memberships cm ON cm.id = b.reported_by_membership_id
                JOIN users u ON u.id = cm.user_id
                WHERE b.task_id=? AND b.status IN ('OPEN','ESCALATED')
                ORDER BY b.id DESC""", (task_id,), one=True)


# ------------------------------------------------------------- notifications
# Six approved events only (FR-NTF-01). In-app channel only (FR-NTF-02).
# Creation is isolated so a notification failure never blocks the main save
# (FR-NTF-06, implemented as failure isolation in MVP).

EVENTS = ['TASK_NEW_FOR_DEPT', 'TASK_ASSIGNED', 'TASK_SUBMITTED',
          'BLOCKER_REPORTED', 'APPROVAL_DECIDED', 'TASK_REASSIGNED']


def notify(recipient_membership_id, event_type, body, entity_type='TASK',
           entity_id=None, tag=None):
    if recipient_membership_id is None:
        return
    m = mem()
    if recipient_membership_id == m['id']:
        return  # never notify the actor about his own action
    try:
        with savepoint():
            ex("""INSERT INTO notifications
                  (company_id, recipient_membership_id, event_type, title, body,
                   actor_name, entity_type, entity_id)
                  VALUES (?,?,?,?,?,?,?,?)""",
               (m['company_id'], recipient_membership_id, tag or event_type,
                body, body, g.user['full_name'], entity_type, entity_id))
    except Exception:
        pass  # notifications must never break the main operation


def unread_count(membership_id):
    r = q("SELECT COUNT(*) AS n FROM notifications WHERE recipient_membership_id=? AND read_at IS NULL",
          (membership_id,), one=True)
    return r['n'] if r else 0


# --------------------------------------------------------------- activity log
# Seven logged action families (PRD section 7 / screen 27 footer).

def log(entity_type, entity_id, label, action, detail='', before=None, after=None):
    m = mem()
    ex("""INSERT INTO activity_logs
          (company_id, actor_membership_id, entity_type, entity_id, entity_label,
           action, detail, before_data, after_data)
          VALUES (?,?,?,?,?,?,?,?,?)""",
       (m['company_id'], m['id'], entity_type, entity_id, label, action, detail,
        json.dumps(before, ensure_ascii=False) if before else None,
        json.dumps(after, ensure_ascii=False) if after else None))


# -------------------------------------------------------------------- metrics
# KPI definitions (PRD leaves them open in FR-DSH-04; fixed here per AC-18):
#   total          = non-deleted tasks (period-filtered by created_at)
#   completed      = status COMPLETED
#   in_progress    = status IN_PROGRESS
#   blocked        = status BLOCKED (shown as «متوقفة» on dashboards)
#   pending        = status PENDING_APPROVAL
#   unassigned     = status NEW with no active assignment
#   overdue        = due_date < today AND status != COMPLETED  (tag — overlaps others)
#   completion %   = completed / total

def _period_start(period):
    if period == 'month':
        return month_start()
    if period == 'quarter':
        return quarter_start()
    return None


def scope_stats(company_id, dept_id=None, period='all'):
    cond = 'tk.company_id=? AND tk.deleted_at IS NULL'
    args = [today(), company_id]
    start = _period_start(period)
    if start:
        cond += ' AND tk.created_at >= ?'
        args.append(start)
    if dept_id:
        cond += ' AND tk.department_id=?'
        args.append(dept_id)
    row = q(f"""
      SELECT COUNT(*) AS total,
        SUM(CASE WHEN tk.status='COMPLETED' THEN 1 ELSE 0 END) AS completed,
        SUM(CASE WHEN tk.status='IN_PROGRESS' THEN 1 ELSE 0 END) AS in_progress,
        SUM(CASE WHEN tk.status='BLOCKED' THEN 1 ELSE 0 END) AS blocked,
        SUM(CASE WHEN tk.status='PENDING_APPROVAL' THEN 1 ELSE 0 END) AS pending,
        SUM(CASE WHEN tk.status='NEW' AND NOT EXISTS
            (SELECT 1 FROM task_assignments ta WHERE ta.task_id=tk.id AND ta.unassigned_at IS NULL)
            THEN 1 ELSE 0 END) AS unassigned,
        SUM(CASE WHEN tk.due_date IS NOT NULL AND tk.due_date < ?
                 AND tk.status != 'COMPLETED' THEN 1 ELSE 0 END) AS overdue
      FROM tasks tk WHERE {cond}""", args, one=True)
    d = dict(row) if row else {}
    for k in ('total', 'completed', 'in_progress', 'blocked', 'pending', 'unassigned', 'overdue'):
        d[k] = d.get(k) or 0
    d['pct'] = round(100 * d['completed'] / d['total']) if d['total'] else 0
    return d


def member_load(dept_id):
    """Workload per member (screen 11): assigned, pending approval, overdue."""
    rows = []
    for m in dept_members(dept_id, active_only=False):
        r = q("""SELECT
                 SUM(CASE WHEN tk.status NOT IN ('COMPLETED') THEN 1 ELSE 0 END) AS assigned,
                 SUM(CASE WHEN tk.status='PENDING_APPROVAL' THEN 1 ELSE 0 END) AS pending,
                 SUM(CASE WHEN tk.due_date IS NOT NULL AND tk.due_date < ?
                          AND tk.status != 'COMPLETED' THEN 1 ELSE 0 END) AS overdue
                 FROM tasks tk
                 JOIN task_assignments ta ON ta.task_id = tk.id AND ta.unassigned_at IS NULL
                 WHERE ta.company_membership_id=? AND tk.deleted_at IS NULL""",
              (today(), m['membership_id']), one=True)
        rows.append({'membership_id': m['membership_id'], 'name': m['full_name'],
                     'status': m['status'], 'role': m['role'],
                     'assigned': (r['assigned'] or 0) if r else 0,
                     'pending': (r['pending'] or 0) if r else 0,
                     'overdue': (r['overdue'] or 0) if r else 0})
    return rows
