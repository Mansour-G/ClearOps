# -*- coding: utf-8 -*-
"""ClearOps — CEO workspace: setup wizard (screens 02–04), dashboard (05),
departments (06–07), org management (08), projects (24–25)."""
import re
import secrets
from datetime import datetime, timedelta
from flask import (Blueprint, render_template, request, redirect, url_for,
                   g, flash, current_app)
from .db import q, ex, commit, now
from .auth import login_required
from . import core
from .core import t, ROLE_CEO, ROLE_MGR, scope_stats, manager_of, dept_members

bp = Blueprint('ceo', __name__)


# ------------------------------------------------------------- setup wizard

@bp.route('/setup', methods=['GET', 'POST'])
@login_required(role=ROLE_CEO)
def setup_step1():
    c = g.company
    if request.method == 'POST':
        name = (request.form.get('name') or '').strip()
        slug = (request.form.get('slug') or '').strip() or c['slug']
        slug = re.sub(r'[^a-z0-9\-]', '-', slug.lower())
        locale = request.form.get('locale') if request.form.get('locale') in ('ar', 'en') else 'ar'
        if not name:
            flash(t('required_fields'))
        else:
            ex('UPDATE companies SET name=?, slug=?, default_locale=? WHERE id=?',
               (name, slug, locale, c['id']))
            commit()
            return redirect(url_for('ceo.setup_step2'))
    return render_template('setup_company.html', step=1)


@bp.route('/setup/departments', methods=['GET', 'POST'])
@login_required(role=ROLE_CEO)
def setup_step2():
    if request.method == 'POST':
        if request.form.get('action') == 'add':
            name = (request.form.get('name') or '').strip()
            if name:
                ex('INSERT INTO departments (company_id, name, description) VALUES (?,?,?)',
                   (g.company['id'], name, request.form.get('description') or ''))
                commit()
            return redirect(url_for('ceo.setup_step2'))
        return redirect(url_for('ceo.setup_step3'))
    depts = _depts_with_managers()
    return render_template('setup_departments.html', step=2, depts=depts)


def _depts_with_managers():
    rows = q('SELECT * FROM departments WHERE company_id=? AND is_active=1 ORDER BY id',
             (g.company['id'],))
    out = []
    for d in rows:
        mgr = manager_of(d['id'])
        pending = q("""SELECT u.full_name FROM company_memberships cm
                       JOIN users u ON u.id = cm.user_id
                       WHERE cm.company_id=? AND cm.status='INVITED'
                       AND cm.role='DEPARTMENT_MANAGER' AND cm.invite_department_id=?""",
                    (g.company['id'], d['id']), one=True)
        out.append({'row': d, 'manager': mgr, 'pending_manager': pending})
    return out


@bp.route('/setup/invites', methods=['GET', 'POST'])
@login_required(role=ROLE_CEO)
def setup_step3():
    if request.method == 'POST':
        if request.form.get('action') == 'invite':
            _create_invite()
            return redirect(url_for('ceo.setup_step3'))
        ex('UPDATE companies SET setup_done=1 WHERE id=?', (g.company['id'],))
        commit()
        return redirect(url_for('ceo.dashboard'))
    return render_template('setup_invites.html', step=3, invites=_invites(),
                           depts=q('SELECT * FROM departments WHERE company_id=? AND is_active=1',
                                   (g.company['id'],)))


def _invites():
    return q("""SELECT cm.*, u.email, u.full_name, d.name AS dept_name
                FROM company_memberships cm
                JOIN users u ON u.id = cm.user_id
                LEFT JOIN departments d ON d.id = cm.invite_department_id
                WHERE cm.company_id=? AND cm.role != 'CEO'
                ORDER BY cm.id DESC""", (g.company['id'],))


def _create_invite():
    """Invite a member (FR-SET-03/04, FR-ORG-01). No email is sent in this
    release: the activation link is displayed for manual handover."""
    email = (request.form.get('email') or '').strip().lower()
    dept_id = request.form.get('department_id', type=int)
    role = request.form.get('role')
    if role not in ('DEPARTMENT_MANAGER', 'TEAM_MEMBER') or not email or '@' not in email:
        flash(t('required_fields'))
        return
    dept = q('SELECT * FROM departments WHERE id=? AND company_id=?',
             (dept_id, g.company['id']), one=True)
    if not dept:
        flash(t('required_fields'))
        return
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
            return
    token = secrets.token_urlsafe(24)
    expires = (datetime.now() + timedelta(days=current_app.config['INVITE_DAYS'])
               ).strftime('%Y-%m-%d %H:%M:%S')
    ex("""INSERT INTO company_memberships
          (company_id, user_id, role, status, invite_token, invite_expires_at,
           invite_department_id)
          VALUES (?,?,?,?,?,?,?)""",
       (g.company['id'], uid, role, 'INVITED', token, expires, dept_id))
    commit()
    flash(t('invite_sent'))


# ---------------------------------------------------------------- dashboard

@bp.route('/dashboard')
@login_required(role=ROLE_CEO)
def dashboard():
    if not g.company['setup_done']:
        return redirect(url_for('ceo.setup_step1'))
    period = request.args.get('period', 'month')
    if period not in ('month', 'quarter', 'all'):
        period = 'month'
    stats = scope_stats(g.company['id'], period=period)
    depts = q('SELECT * FROM departments WHERE company_id=? AND is_active=1 ORDER BY id',
              (g.company['id'],))
    dept_rows = [{'dept': d, 'stats': scope_stats(g.company['id'], d['id'], period)}
                 for d in depts]
    return render_template('dashboard_ceo.html', stats=stats, dept_rows=dept_rows,
                           period=period)


# -------------------------------------------------------------- departments

@bp.route('/departments')
@login_required(role=ROLE_CEO)
def departments():
    depts = q('SELECT * FROM departments WHERE company_id=? AND is_active=1 ORDER BY id',
              (g.company['id'],))
    cards = []
    for d in depts:
        cards.append({'dept': d, 'manager': manager_of(d['id']),
                      'stats': scope_stats(g.company['id'], d['id'])})
    return render_template('departments.html', cards=cards)


@bp.route('/departments/<int:dept_id>')
@login_required(role=ROLE_CEO)
def department_detail(dept_id):
    dept = q('SELECT * FROM departments WHERE id=? AND company_id=?',
             (dept_id, g.company['id']), one=True)
    if not dept:
        flash(t('task_not_found'))
        return redirect(url_for('ceo.departments'))
    stats = scope_stats(g.company['id'], dept_id)
    tasks = core.tasks_where(g.company['id'], 'tk.department_id=?', (dept_id,))
    escalated = q("""SELECT b.*, tk.title AS task_title, tk.id AS task_id,
                     u.full_name AS reporter_name
                     FROM task_blockers b
                     JOIN tasks tk ON tk.id = b.task_id
                     JOIN company_memberships cm ON cm.id = b.reported_by_membership_id
                     JOIN users u ON u.id = cm.user_id
                     WHERE tk.company_id=? AND tk.department_id=? AND b.status='ESCALATED'
                     AND tk.deleted_at IS NULL ORDER BY b.id DESC""",
                  (g.company['id'], dept_id))
    members = dept_members(dept_id, active_only=False)
    return render_template('department_detail.html', dept=dept, stats=stats,
                           tasks=tasks, manager=manager_of(dept_id),
                           escalated=escalated, members=members)


# ----------------------------------------------------------- org management

@bp.route('/org', methods=['GET', 'POST'])
@login_required(role=ROLE_CEO)
def org():
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'add_dept':
            name = (request.form.get('name') or '').strip()
            if name:
                ex('INSERT INTO departments (company_id, name, description) VALUES (?,?,?)',
                   (g.company['id'], name, request.form.get('description') or ''))
                commit()
                flash(t('saved'))
        elif action == 'change_manager':
            _change_manager()
        elif action == 'invite':
            _create_invite()
        elif action == 'move_member':
            _move_member()
        return redirect(url_for('ceo.org'))
    depts = _depts_with_managers()
    members = q("""SELECT cm.id, cm.role, cm.status, cm.invite_token, u.full_name, u.email,
                   d.name AS dept_name
                   FROM company_memberships cm
                   JOIN users u ON u.id = cm.user_id
                   LEFT JOIN department_memberships dm
                     ON dm.company_membership_id = cm.id AND dm.status='ACTIVE'
                   LEFT JOIN departments d ON d.id = dm.department_id
                   WHERE cm.company_id=? AND cm.role != 'CEO'
                   ORDER BY cm.id""", (g.company['id'],))
    # invited members have no department membership yet → show invited dept
    invited_depts = {r['id']: r['dept_name'] for r in q(
        """SELECT cm.id, d.name AS dept_name FROM company_memberships cm
           JOIN departments d ON d.id = cm.invite_department_id
           WHERE cm.company_id=? AND cm.status='INVITED'""", (g.company['id'],))}
    all_depts = q('SELECT * FROM departments WHERE company_id=? AND is_active=1',
                  (g.company['id'],))
    actives = q("""SELECT cm.id, u.full_name FROM company_memberships cm
                   JOIN users u ON u.id = cm.user_id
                   WHERE cm.company_id=? AND cm.status='ACTIVE' AND cm.role != 'CEO'""",
                (g.company['id'],))
    return render_template('org_manage.html', depts=depts, members=members,
                           all_depts=all_depts, actives=actives,
                           invited_depts=invited_depts)


def _change_manager():
    """FR-ORG-02 is an open point (flow undesigned). Minimal default:
    the chosen active membership becomes the department manager; a team member
    is promoted to DEPARTMENT_MANAGER and joined to the department."""
    dept_id = request.form.get('department_id', type=int)
    mid = request.form.get('membership_id', type=int)
    dept = q('SELECT * FROM departments WHERE id=? AND company_id=?',
             (dept_id, g.company['id']), one=True)
    m = q("SELECT * FROM company_memberships WHERE id=? AND company_id=? AND status='ACTIVE'",
          (mid, g.company['id']), one=True)
    if not dept or not m:
        flash(t('required_fields'))
        return
    if m['role'] == 'TEAM_MEMBER':
        ex("UPDATE company_memberships SET role='DEPARTMENT_MANAGER' WHERE id=?", (mid,))
    ex('UPDATE departments SET manager_membership_id=? WHERE id=?', (mid, dept_id))
    ex("""INSERT INTO department_memberships (department_id, company_membership_id)
          VALUES (?,?) ON CONFLICT DO NOTHING""", (dept_id, mid))
    commit()
    flash(t('manager_changed'))


def _move_member():
    """FR-ORG-02 open point. Minimal default: close the old department
    membership; active assignments on non-completed tasks of the old
    department are unassigned (history kept, FR-DAT-04)."""
    mid = request.form.get('membership_id', type=int)
    dept_id = request.form.get('department_id', type=int)
    m = q("SELECT * FROM company_memberships WHERE id=? AND company_id=?",
          (mid, g.company['id']), one=True)
    dept = q('SELECT * FROM departments WHERE id=? AND company_id=?',
             (dept_id, g.company['id']), one=True)
    if not m or not dept:
        flash(t('required_fields'))
        return
    old = core.member_department(mid)
    if old and old['id'] != dept_id:
        ex("""UPDATE department_memberships SET status='LEFT'
              WHERE company_membership_id=? AND department_id=?""", (mid, old['id']))
        ex("""UPDATE task_assignments SET unassigned_at=?
              WHERE unassigned_at IS NULL AND company_membership_id=? AND task_id IN
              (SELECT id FROM tasks WHERE department_id=? AND status != 'COMPLETED')""",
           (now(), mid, old['id']))
    ex("""INSERT INTO department_memberships (department_id, company_membership_id)
          VALUES (?,?) ON CONFLICT DO NOTHING""", (dept_id, mid))
    ex("""UPDATE department_memberships SET status='ACTIVE'
          WHERE department_id=? AND company_membership_id=?""", (dept_id, mid))
    commit()
    flash(t('member_moved'))


# ----------------------------------------------------------------- projects

@bp.route('/projects')
@login_required()
def projects():
    m = g.membership
    if m['role'] == core.ROLE_MEMBER:  # FR-PRJ-07: not in member navigation
        flash(t('not_allowed'))
        return redirect(url_for('index'))
    tab = request.args.get('tab', 'active')
    status = {'active': 'ACTIVE', 'completed': 'COMPLETED', 'archived': 'ARCHIVED'}.get(tab, 'ACTIVE')
    rows = q('SELECT * FROM projects WHERE company_id=? AND status=? ORDER BY id DESC',
             (m['company_id'], status))
    out = []
    for p in rows:
        depts = q("""SELECT DISTINCT d.name FROM tasks tk
                     JOIN departments d ON d.id = tk.department_id
                     WHERE tk.project_id=? AND tk.deleted_at IS NULL""", (p['id'],))
        n = q('SELECT COUNT(*) AS n FROM tasks WHERE project_id=? AND deleted_at IS NULL',
              (p['id'],), one=True)
        out.append({'p': p, 'depts': [d['name'] for d in depts], 'n': n['n']})
    return render_template('projects.html', rows=out, tab=tab,
                           can_create=(m['role'] in (ROLE_CEO, ROLE_MGR)))


@bp.route('/projects/new', methods=['POST'])
@login_required()
def project_new():
    # Managers may create projects too (added 2026-12-04, resolving the open
    # question in FR-PRJ-07); never team members.
    if g.membership['role'] not in (ROLE_CEO, ROLE_MGR):
        flash(t('not_allowed'))
        return redirect(url_for('ceo.projects'))
    name = (request.form.get('name') or '').strip()
    if not name:
        flash(t('required_fields'))
        return redirect(url_for('ceo.projects'))
    ex("""INSERT INTO projects (company_id, name, description, start_date, due_date,
          created_by_membership_id) VALUES (?,?,?,?,?,?)""",
       (g.company['id'], name, request.form.get('description') or '',
        request.form.get('start_date') or None, request.form.get('due_date') or None,
        g.membership['id']))
    commit()
    flash(t('saved'))
    return redirect(url_for('ceo.projects'))


@bp.route('/projects/<int:project_id>', methods=['GET', 'POST'])
@login_required()
def project_detail(project_id):
    m = g.membership
    if m['role'] == core.ROLE_MEMBER:
        flash(t('not_allowed'))
        return redirect(url_for('index'))
    p = q('SELECT * FROM projects WHERE id=? AND company_id=?',
          (project_id, m['company_id']), one=True)
    if not p:
        flash(t('task_not_found'))
        return redirect(url_for('ceo.projects'))
    if request.method == 'POST':
        if m['role'] not in (ROLE_CEO, ROLE_MGR):
            flash(t('not_allowed'))
            return redirect(url_for('ceo.project_detail', project_id=project_id))
        if request.form.get('action') == 'link':
            task_id = request.form.get('task_id', type=int)
            tk = q('SELECT * FROM tasks WHERE id=? AND company_id=? AND deleted_at IS NULL',
                   (task_id, m['company_id']), one=True)
            # A manager links only his own department's tasks; the CEO, any.
            if tk and m['role'] == ROLE_MGR and not core.is_dept_manager_of(m, tk['department_id']):
                tk = None
            if tk:
                ex('UPDATE tasks SET project_id=?, updated_at=? WHERE id=?',
                   (project_id, now(), task_id))
                commit()
                flash(t('saved'))
        elif request.form.get('action') == 'set_status':
            st = request.form.get('status')
            if st in ('ACTIVE', 'COMPLETED', 'ARCHIVED'):
                ex('UPDATE projects SET status=? WHERE id=?', (st, project_id))
                commit()
                flash(t('saved'))
        return redirect(url_for('ceo.project_detail', project_id=project_id))
    tasks = core.tasks_where(m['company_id'], 'tk.project_id=?', (project_id,))
    depts = q("""SELECT DISTINCT d.name FROM tasks tk
                 JOIN departments d ON d.id = tk.department_id
                 WHERE tk.project_id=? AND tk.deleted_at IS NULL""", (project_id,))
    if m['role'] == ROLE_MGR:
        my_dept = core.dept_of_manager(m)
        unlinked = q("""SELECT id, title FROM tasks
                        WHERE company_id=? AND department_id=? AND project_id IS NULL
                        AND deleted_at IS NULL ORDER BY id DESC LIMIT 100""",
                     (m['company_id'], my_dept['id'] if my_dept else 0))
    else:
        unlinked = q("""SELECT id, title FROM tasks
                        WHERE company_id=? AND project_id IS NULL AND deleted_at IS NULL
                        ORDER BY id DESC LIMIT 100""", (m['company_id'],))
    return render_template('project_detail.html', p=p, tasks=tasks,
                           depts=[d['name'] for d in depts], unlinked=unlinked,
                           can_manage=(m['role'] in (ROLE_CEO, ROLE_MGR)))
