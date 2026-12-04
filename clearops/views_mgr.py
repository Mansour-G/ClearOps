# -*- coding: utf-8 -*-
"""ClearOps — department manager workspace: dashboard (09), department tasks
(10), team members (11), blockers & escalation (12)."""
import secrets
from datetime import datetime, timedelta
from flask import (Blueprint, render_template, request, redirect, url_for,
                   g, flash, current_app, session)
from .db import q, ex, commit, today
from .auth import login_required
from . import core
from .core import t, ROLE_MGR, dept_of_manager, scope_stats, member_load

bp = Blueprint('mgr', __name__, url_prefix='/dept')


def _my_dept():
    d = dept_of_manager(g.membership)
    if not d:
        flash(t('not_allowed'))
    return d


@bp.route('/switch/<int:dept_id>')
@login_required(role=ROLE_MGR)
def switch_department(dept_id):
    """For a manager of more than one department (added 2026-12-04): pick
    which one `dept_of_manager` returns for the rest of this session."""
    depts = core.depts_of_manager(g.membership)
    if any(d['id'] == dept_id for d in depts):
        session['dept_id'] = dept_id
    return redirect(request.referrer or url_for('mgr.dashboard'))


@bp.route('/dashboard')
@login_required(role=ROLE_MGR)
def dashboard():
    dept = _my_dept()
    if not dept:
        # Rendered here, not redirected to index() — index() sends every
        # manager straight back to this route, which was an infinite loop
        # for an account with the DEPARTMENT_MANAGER role but no department
        # of its own (found live 2026-12-04, e.g. after a manager change).
        return render_template('no_department.html')
    stats = scope_stats(g.company['id'], dept['id'])
    load = member_load(dept['id'])
    blockers = q("""SELECT b.*, tk.title AS task_title, tk.id AS task_id,
                    u.full_name AS reporter_name
                    FROM task_blockers b
                    JOIN tasks tk ON tk.id = b.task_id
                    JOIN company_memberships cm ON cm.id = b.reported_by_membership_id
                    JOIN users u ON u.id = cm.user_id
                    WHERE tk.company_id=? AND tk.department_id=?
                    AND b.status IN ('OPEN','ESCALATED') AND tk.deleted_at IS NULL
                    ORDER BY b.id DESC LIMIT 4""",
                 (g.company['id'], dept['id']))
    return render_template('dashboard_mgr.html', dept=dept, stats=stats,
                           load=load, blockers=blockers)


@bp.route('/tasks')
@login_required(role=ROLE_MGR)
def dept_tasks():
    dept = _my_dept()
    if not dept:
        return redirect(url_for('mgr.dashboard'))
    tab = request.args.get('tab', 'all')
    where, args = 'tk.department_id=?', [dept['id']]
    if tab == 'unassigned':
        where += (" AND tk.status='NEW' AND NOT EXISTS (SELECT 1 FROM task_assignments x"
                  " WHERE x.task_id=tk.id AND x.unassigned_at IS NULL)")
    elif tab == 'pending':
        where += " AND tk.status='PENDING_APPROVAL'"
    elif tab == 'overdue':
        where += " AND tk.due_date IS NOT NULL AND tk.due_date < ? AND tk.status != 'COMPLETED'"
        args.append(today())
    elif tab == 'blocked':
        where += " AND tk.status='BLOCKED'"
    tasks = core.tasks_where(g.company['id'], where, args)
    members = core.dept_members(dept['id'])
    return render_template('dept_tasks.html', dept=dept, tasks=tasks, tab=tab,
                           members=members)


@bp.route('/members')
@login_required(role=ROLE_MGR)
def members():
    dept = _my_dept()
    if not dept:
        return redirect(url_for('mgr.dashboard'))
    member = request.args.get('member', type=int)
    member_tasks = None
    member_name = None
    if member:
        rows = core.tasks_where(
            g.company['id'],
            """tk.department_id=? AND EXISTS (SELECT 1 FROM task_assignments x
               WHERE x.task_id=tk.id AND x.unassigned_at IS NULL
               AND x.company_membership_id=?)""", (dept['id'], member))
        member_tasks = rows
        who = core.membership_display(member)
        member_name = who['full_name'] if who else None
    invites = q("""SELECT cm.id, cm.status, cm.invite_token, u.email, u.full_name
                   FROM company_memberships cm JOIN users u ON u.id = cm.user_id
                   WHERE cm.invite_department_id=? AND cm.company_id=? AND cm.role='TEAM_MEMBER'
                   ORDER BY cm.id DESC""", (dept['id'], g.company['id']))
    return render_template('team_members.html', dept=dept,
                           load=member_load(dept['id']),
                           member_tasks=member_tasks, member_name=member_name,
                           member_id=member, invites=invites)


@bp.route('/members/invite', methods=['POST'])
@login_required(role=ROLE_MGR)
def invite_member():
    """A manager invites team members straight into his own department
    (added 2026-12-04; previously only the CEO could invite anyone, FR-SET-03).
    Always role TEAM_MEMBER: appointing another manager stays a CEO decision."""
    dept = _my_dept()
    if not dept:
        return redirect(url_for('mgr.dashboard'))
    email = (request.form.get('email') or '').strip().lower()
    if not email or '@' not in email:
        flash(t('required_fields'))
        return redirect(url_for('mgr.members'))
    user = q('SELECT * FROM users WHERE lower(email)=?', (email,), one=True)
    if not user:
        name = request.form.get('full_name') or email.split('@')[0]
        uid = ex('INSERT INTO users (email, full_name) VALUES (?,?)', (email, name))
    else:
        uid = user['id']
        existing = q('SELECT 1 FROM company_memberships WHERE company_id=? AND user_id=?',
                     (g.company['id'], uid), one=True)
        if existing:
            flash(t('invite_sent'))
            return redirect(url_for('mgr.members'))
    token = secrets.token_urlsafe(24)
    expires = (datetime.now() + timedelta(days=current_app.config['INVITE_DAYS'])
               ).strftime('%Y-%m-%d %H:%M:%S')
    ex("""INSERT INTO company_memberships
          (company_id, user_id, role, status, invite_token, invite_expires_at,
           invite_department_id)
          VALUES (?,?,?,?,?,?,?)""",
       (g.company['id'], uid, 'TEAM_MEMBER', 'INVITED', token, expires, dept['id']))
    commit()
    flash(t('invite_sent'))
    return redirect(url_for('mgr.members'))


@bp.route('/blockers')
@login_required(role=ROLE_MGR)
def blockers():
    dept = _my_dept()
    if not dept:
        return redirect(url_for('mgr.dashboard'))
    tab = request.args.get('tab', 'open')
    status = {'open': 'OPEN', 'escalated': 'ESCALATED', 'resolved': 'RESOLVED'}.get(tab, 'OPEN')
    rows = q("""SELECT b.*, tk.title AS task_title, tk.id AS task_id, tk.status AS task_status,
                u.full_name AS reporter_name
                FROM task_blockers b
                JOIN tasks tk ON tk.id = b.task_id
                JOIN company_memberships cm ON cm.id = b.reported_by_membership_id
                JOIN users u ON u.id = cm.user_id
                WHERE tk.company_id=? AND tk.department_id=? AND b.status=?
                AND tk.deleted_at IS NULL
                ORDER BY b.id DESC""", (g.company['id'], dept['id'], status))
    return render_template('blockers.html', dept=dept, rows=rows, tab=tab)
