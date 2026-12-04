# -*- coding: utf-8 -*-
"""ClearOps — shared task routes: create/edit/detail, lifecycle transitions,
approval cycle, blockers & escalation, attachments, soft delete, reassignment,
notifications screen, activity log screen.

Every POST re-checks authorization server-side (NFR-SEC-03/05)."""
import uuid
from flask import (Blueprint, render_template, request, redirect, url_for,
                   g, flash, current_app, abort)
from werkzeug.utils import secure_filename
from .db import q, ex, commit, now, today, days_ago
from .auth import login_required
from .i18n import translate
from . import core, storage
from .core import (mem, t, ROLE_CEO, ROLE_MGR, ROLE_MEMBER, get_task,
                   can_view_task, can_edit_task, can_delete_task,
                   can_transition, apply_status, open_blocker, notify, log,
                   manager_of, dept_members, dept_of_manager, member_department,
                   is_task_assignee)

bp = Blueprint('tasks', __name__)


def _company_locale():
    return g.company['default_locale'] if g.company else 'ar'


def tc(key, **kw):
    """Translate in the company default locale (stored notification text)."""
    return translate(_company_locale(), key, **kw)


def _task_or_404(task_id, include_deleted=False):
    task = get_task(g.membership['company_id'], task_id, include_deleted)
    if not task or not can_view_task(g.membership, task):
        abort(404)
    return task


def _redirect_back(task_id=None):
    ref = request.form.get('back') or request.referrer
    if ref:
        return redirect(ref)
    if task_id:
        return redirect(url_for('tasks.detail', task_id=task_id))
    return redirect(url_for('index'))


# ------------------------------------------------------------- create / edit

@bp.route('/tasks/new', methods=['GET', 'POST'])
@login_required()
def create():
    m = g.membership
    if m['role'] == ROLE_MEMBER:
        flash(t('not_allowed'))
        return redirect(url_for('index'))
    if m['role'] == ROLE_CEO:
        depts = q('SELECT * FROM departments WHERE company_id=? AND is_active=1 ORDER BY id',
                  (m['company_id'],))
        fixed_dept = None
    else:
        d = dept_of_manager(m)
        if not d:
            flash(t('not_allowed'))
            return redirect(url_for('index'))
        depts = [d]
        fixed_dept = d
    projects = q("SELECT * FROM projects WHERE company_id=? AND status='ACTIVE' ORDER BY name",
                 (m['company_id'],))

    if request.method == 'POST':
        dept_id = fixed_dept['id'] if fixed_dept else request.form.get('department_id', type=int)
        title = (request.form.get('title') or '').strip()
        dept = q('SELECT * FROM departments WHERE id=? AND company_id=? AND is_active=1',
                 (dept_id, m['company_id']), one=True)
        if not dept or not title:
            flash(t('required_fields'))
        else:
            assignee_id = request.form.get('assignee_id', type=int) or None
            if assignee_id:
                valid = any(x['membership_id'] == assignee_id for x in dept_members(dept['id']))
                if not valid:
                    flash(t('not_allowed'))
                    return redirect(url_for('tasks.create'))
            project_id = request.form.get('project_id', type=int) or None
            if project_id:
                pr = q('SELECT id FROM projects WHERE id=? AND company_id=?',
                       (project_id, m['company_id']), one=True)
                project_id = pr['id'] if pr else None
            task_id = ex("""INSERT INTO tasks
                (company_id, department_id, project_id, created_by_membership_id,
                 title, description, priority, status, start_date, due_date)
                VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (m['company_id'], dept['id'], project_id, m['id'], title,
                 request.form.get('description') or '',
                 request.form.get('priority') or 'MEDIUM', 'NEW',
                 request.form.get('start_date') or None,
                 request.form.get('due_date') or None))
            log('TASK', task_id, title, 'TASK_CREATED', '')
            mgr = manager_of(dept['id'])
            if assignee_id:
                ex("""INSERT INTO task_assignments
                      (task_id, company_membership_id, assigned_by_membership_id)
                      VALUES (?,?,?)""", (task_id, assignee_id, m['id']))
                who = core.membership_display(assignee_id)
                # Event 2: assignee + department manager (FR-NTF, event table)
                notify(assignee_id, 'TASK_ASSIGNED',
                       tc('nb_assigned', name=who['full_name'], title=title),
                       entity_id=task_id, tag='TASK_ASSIGNED')
                if mgr:
                    notify(mgr['membership_id'], 'TASK_ASSIGNED',
                           tc('nb_assigned', name=who['full_name'], title=title),
                           entity_id=task_id, tag='TASK_ASSIGNED')
            else:
                # Event 1: unassigned task → department manager (FR-TASK-03)
                if mgr:
                    notify(mgr['membership_id'], 'TASK_NEW_FOR_DEPT',
                           tc('nb_new_for_dept', dept=dept['name'], title=title),
                           entity_id=task_id, tag='TASK_NEW_FOR_DEPT')
            commit()
            flash(t('saved'))
            return redirect(url_for('tasks.detail', task_id=task_id))
    return render_template('task_form.html', mode='create', depts=depts,
                           fixed_dept=fixed_dept, projects=projects, task=None,
                           members_by_dept=_members_by_dept(depts))


def _members_by_dept(depts):
    return {d['id']: [dict(x) for x in dept_members(d['id'])] for d in depts}


@bp.route('/tasks/<int:task_id>/edit', methods=['GET', 'POST'])
@login_required()
def edit(task_id):
    task = _task_or_404(task_id)
    if not can_edit_task(g.membership, task):
        flash(t('completed_final') if task['status'] == 'COMPLETED' else t('not_allowed'))
        return redirect(url_for('tasks.detail', task_id=task_id))
    dept = q('SELECT * FROM departments WHERE id=?', (task['department_id'],), one=True)
    members = dept_members(dept['id'])
    projects = q("SELECT * FROM projects WHERE company_id=? AND status='ACTIVE' ORDER BY name",
                 (g.membership['company_id'],))
    if request.method == 'POST':
        title = (request.form.get('title') or '').strip()
        if not title:
            flash(t('required_fields'))
        else:
            project_id = request.form.get('project_id', type=int) or None
            ex("""UPDATE tasks SET title=?, description=?, priority=?, project_id=?,
                  start_date=?, due_date=?, updated_at=? WHERE id=?""",
               (title, request.form.get('description') or '',
                request.form.get('priority') or task['priority'], project_id,
                request.form.get('start_date') or None,
                request.form.get('due_date') or None, now(), task_id))
            log('TASK', task_id, title, 'TASK_UPDATED', '')
            new_assignee = request.form.get('assignee_id', type=int) or None
            if new_assignee != task['assignee_membership_id']:
                _do_reassign(task, new_assignee)
            commit()
            flash(t('saved'))
            return redirect(url_for('tasks.detail', task_id=task_id))
    return render_template('task_form.html', mode='edit', depts=[dept],
                           fixed_dept=dept, projects=projects, task=task,
                           members_by_dept={dept['id']: [dict(x) for x in members]})


def _do_reassign(task, new_assignee_id):
    """Reassignment keeps history (FR-TASK-08 / FR-DAT-04). Assigning someone
    to a still-NEW task starts it (section 5: "مدير القسم عند الإسناد"), so
    assigning is one step instead of assign-then-separately-start, and a task
    never ends up IN_PROGRESS with nobody attached to it (fixed 2026-12-04)."""
    if task['assignee_membership_id']:
        ex('UPDATE task_assignments SET unassigned_at=? WHERE task_id=? AND unassigned_at IS NULL',
           (now(), task['id']))
    detail = ''
    if new_assignee_id:
        valid = any(x['membership_id'] == new_assignee_id
                    for x in dept_members(task['department_id']))
        if not valid:
            return
        ex("""INSERT INTO task_assignments
              (task_id, company_membership_id, assigned_by_membership_id)
              VALUES (?,?,?)""", (task['id'], new_assignee_id, mem()['id']))
        who = core.membership_display(new_assignee_id)
        detail = t('to_member', name=who['full_name'])
        # Event 6: reassignment → new assignee + department manager
        notify(new_assignee_id, 'TASK_REASSIGNED',
               tc('nb_reassigned', title=task['title']),
               entity_id=task['id'], tag='TASK_REASSIGNED')
        mgr = manager_of(task['department_id'])
        if mgr:
            notify(mgr['membership_id'], 'TASK_REASSIGNED',
                   tc('nb_reassigned', title=task['title']),
                   entity_id=task['id'], tag='TASK_REASSIGNED')
        if task['status'] == 'NEW':
            apply_status(task, 'IN_PROGRESS', mem())
    log('TASK', task['id'], task['title'], 'TASK_REASSIGNED', detail)


@bp.route('/tasks/<int:task_id>/reassign', methods=['POST'])
@login_required()
def reassign(task_id):
    task = _task_or_404(task_id)
    if not can_edit_task(g.membership, task):
        flash(t('not_allowed'))
        return _redirect_back(task_id)
    _do_reassign(task, request.form.get('assignee_id', type=int) or None)
    commit()
    flash(t('saved'))
    return _redirect_back(task_id)


# ------------------------------------------------------------------- detail

@bp.route('/tasks/<int:task_id>')
@login_required()
def detail(task_id):
    task = _task_or_404(task_id)
    m = g.membership
    attachments = q("""SELECT a.*, u.full_name AS uploader_name FROM task_attachments a
                       JOIN company_memberships cm ON cm.id = a.uploaded_by_membership_id
                       JOIN users u ON u.id = cm.user_id
                       WHERE a.task_id=? AND a.deleted_at IS NULL ORDER BY a.id""", (task_id,))
    blocker = open_blocker(task_id)
    approvals = q("""SELECT ap.*, su.full_name AS submitter_name, ru.full_name AS reviewer_name
                     FROM task_approvals ap
                     JOIN company_memberships scm ON scm.id = ap.submitted_by_membership_id
                     JOIN users su ON su.id = scm.user_id
                     LEFT JOIN company_memberships rcm ON rcm.id = ap.reviewer_membership_id
                     LEFT JOIN users ru ON ru.id = rcm.user_id
                     WHERE ap.task_id=? ORDER BY ap.id DESC""", (task_id,))
    task_activity = []
    if m['role'] in (ROLE_CEO, ROLE_MGR):
        task_activity = q("""SELECT al.*, u.full_name AS actor_name FROM activity_logs al
                             JOIN company_memberships cm ON cm.id = al.actor_membership_id
                             JOIN users u ON u.id = cm.user_id
                             WHERE al.entity_type='TASK' AND al.entity_id=? AND al.company_id=?
                             ORDER BY al.id DESC LIMIT 20""",
                          (task_id, m['company_id']))
    mgr = manager_of(task['department_id'])
    dept_mems = dept_members(task['department_id']) if can_edit_task(m, task) else []
    # Allowed generic transitions for the status-update dialog
    allowed = []
    for to in ('IN_PROGRESS', 'PENDING_APPROVAL'):
        pair_ok = can_transition(m, task, to)
        if to == 'PENDING_APPROVAL':
            continue  # submission has its own flow/dialog
        if pair_ok:
            allowed.append(to)
    can_submit = can_transition(m, task, 'PENDING_APPROVAL')
    can_block = can_transition(m, task, 'BLOCKED')
    can_review = task['status'] == 'PENDING_APPROVAL' and core.can_view_review(m, task)
    return render_template('task_detail.html', task=task, attachments=attachments,
                           blocker=blocker, approvals=approvals, manager=mgr,
                           allowed_transitions=allowed, can_submit=can_submit,
                           can_block=can_block, task_activity=task_activity,
                           dept_mems=dept_mems, can_review=can_review,
                           can_edit=can_edit_task(m, task),
                           can_delete=can_delete_task(m, task))


# -------------------------------------------------------------- transitions

@bp.route('/tasks/<int:task_id>/status', methods=['POST'])
@login_required()
def status(task_id):
    task = _task_or_404(task_id)
    to = request.form.get('to')
    if to not in core.STATUSES or to in ('COMPLETED',):
        flash(t('invalid_transition'))
        return _redirect_back(task_id)
    if to in ('PENDING_APPROVAL',):
        return _submit_internal(task)
    if not can_transition(g.membership, task, to):
        flash(t('invalid_transition'))
        return _redirect_back(task_id)
    if task['status'] == 'BLOCKED' and to == 'IN_PROGRESS':
        b = open_blocker(task_id)
        if b:
            ex("""UPDATE task_blockers SET status='RESOLVED', resolved_at=?,
                  resolved_by_membership_id=? WHERE id=?""",
               (now(), g.membership['id'], b['id']))
            log('TASK', task_id, task['title'], 'BLOCKER_RESOLVED', '')
    apply_status(task, to, g.membership)
    commit()
    flash(t('saved'))
    return _redirect_back(task_id)


# ----------------------------------------------------------------- approval

@bp.route('/tasks/<int:task_id>/submit', methods=['POST'])
@login_required()
def submit(task_id):
    task = _task_or_404(task_id)
    return _submit_internal(task)


def _submit_internal(task):
    m = g.membership
    if not can_transition(m, task, 'PENDING_APPROVAL'):
        flash(t('invalid_transition'))
        return _redirect_back(task['id'])
    note = request.form.get('note') or None
    ex("""INSERT INTO task_approvals (task_id, submitted_by_membership_id, submission_note)
          VALUES (?,?,?)""", (task['id'], m['id'], note))
    apply_status(task, 'PENDING_APPROVAL', m)
    log('TASK', task['id'], task['title'], 'SUBMITTED',
        t('first_submission') if not q(
            'SELECT 1 FROM task_approvals WHERE task_id=? AND decision IS NOT NULL',
            (task['id'],), one=True) else '')
    mgr = manager_of(task['department_id'])
    if mgr:
        notify(mgr['membership_id'], 'TASK_SUBMITTED',
               tc('nb_submitted', name=g.user['full_name'], title=task['title']),
               entity_id=task['id'], tag='TASK_SUBMITTED')
    commit()
    flash(t('saved'))
    return redirect(url_for('tasks.detail', task_id=task['id']))


@bp.route('/tasks/<int:task_id>/review')
@login_required()
def review(task_id):
    task = _task_or_404(task_id)
    if not core.can_view_review(g.membership, task):
        flash(t('not_allowed'))
        return redirect(url_for('tasks.detail', task_id=task_id))
    approvals = q("""SELECT ap.*, su.full_name AS submitter_name, ru.full_name AS reviewer_name
                     FROM task_approvals ap
                     JOIN company_memberships scm ON scm.id = ap.submitted_by_membership_id
                     JOIN users su ON su.id = scm.user_id
                     LEFT JOIN company_memberships rcm ON rcm.id = ap.reviewer_membership_id
                     LEFT JOIN users ru ON ru.id = rcm.user_id
                     WHERE ap.task_id=? ORDER BY ap.id DESC""", (task_id,))
    attachments = q("""SELECT a.*, u.full_name AS uploader_name FROM task_attachments a
                       JOIN company_memberships cm ON cm.id = a.uploaded_by_membership_id
                       JOIN users u ON u.id = cm.user_id
                       WHERE a.task_id=? AND a.deleted_at IS NULL ORDER BY a.id""", (task_id,))
    current = next((a for a in approvals if a['decision'] is None), None)
    return render_template('review.html', task=task, approvals=approvals,
                           attachments=attachments, current=current)


@bp.route('/tasks/<int:task_id>/approve', methods=['POST'])
@login_required()
def approve(task_id):
    task = _task_or_404(task_id)
    m = g.membership
    # FR-APR-03/05 + FR-DAT-03: only the correct department manager, never the owner.
    if not can_transition(m, task, 'COMPLETED') or is_task_assignee(m, task):
        flash(t('not_allowed'))
        return _redirect_back(task_id)
    cur = q('SELECT * FROM task_approvals WHERE task_id=? AND decision IS NULL ORDER BY id DESC',
            (task_id,), one=True)
    if cur:
        ex("""UPDATE task_approvals SET decision='APPROVED', reviewer_membership_id=?,
              review_note=?, decided_at=? WHERE id=?""",
           (m['id'], request.form.get('note') or None, now(), cur['id']))
    apply_status(task, 'COMPLETED', m)
    log('TASK', task_id, task['title'], 'APPROVED', request.form.get('note') or '')
    if task['assignee_membership_id']:
        notify(task['assignee_membership_id'], 'APPROVAL_DECIDED',
               tc('nb_approved', title=task['title']),
               entity_id=task_id, tag='APPROVAL_APPROVED')
    commit()
    flash(t('saved'))
    return redirect(url_for('tasks.detail', task_id=task_id))


@bp.route('/tasks/<int:task_id>/return', methods=['POST'])
@login_required()
def return_task(task_id):
    task = _task_or_404(task_id)
    m = g.membership
    reason = (request.form.get('reason') or '').strip()
    if not can_transition(m, task, 'IN_PROGRESS') or task['status'] != 'PENDING_APPROVAL':
        flash(t('not_allowed'))
        return _redirect_back(task_id)
    if not reason:  # FR-APR-04: reason is mandatory
        flash(t('reason_required'))
        return _redirect_back(task_id)
    cur = q('SELECT * FROM task_approvals WHERE task_id=? AND decision IS NULL ORDER BY id DESC',
            (task_id,), one=True)
    if cur:
        ex("""UPDATE task_approvals SET decision='RETURNED', reviewer_membership_id=?,
              review_note=?, decided_at=? WHERE id=?""", (m['id'], reason, now(), cur['id']))
    apply_status(task, 'IN_PROGRESS', m)
    log('TASK', task_id, task['title'], 'RETURNED', reason)
    if task['assignee_membership_id']:
        notify(task['assignee_membership_id'], 'APPROVAL_DECIDED',
               tc('nb_returned', title=task['title']),
               entity_id=task_id, tag='APPROVAL_RETURNED')
    commit()
    flash(t('saved'))
    return redirect(url_for('tasks.detail', task_id=task_id))


# ----------------------------------------------------------------- blockers

@bp.route('/tasks/<int:task_id>/blocker', methods=['POST'])
@login_required()
def report_blocker(task_id):
    task = _task_or_404(task_id)
    m = g.membership
    desc = (request.form.get('description') or '').strip()
    if not can_transition(m, task, 'BLOCKED'):
        flash(t('invalid_transition'))
        return _redirect_back(task_id)
    if not desc:  # FR-BLK-01: description required
        flash(t('required_fields'))
        return _redirect_back(task_id)
    ex("""INSERT INTO task_blockers (task_id, reported_by_membership_id, description)
          VALUES (?,?,?)""", (task_id, m['id'], desc))
    apply_status(task, 'BLOCKED', m)
    log('TASK', task_id, task['title'], 'BLOCKER', desc)
    mgr = manager_of(task['department_id'])
    if mgr:
        notify(mgr['membership_id'], 'BLOCKER_REPORTED',
               tc('nb_blocker', title=task['title']),
               entity_id=task_id, tag='BLOCKER_REPORTED')
    commit()
    flash(t('saved'))
    return redirect(url_for('tasks.detail', task_id=task_id))


def _blocker_or_404(blocker_id):
    b = q("""SELECT b.*, tk.company_id, tk.department_id, tk.title AS task_title,
             tk.id AS task_id
             FROM task_blockers b JOIN tasks tk ON tk.id = b.task_id
             WHERE b.id=?""", (blocker_id,), one=True)
    if not b or b['company_id'] != g.membership['company_id']:
        abort(404)
    return b


@bp.route('/blockers/<int:blocker_id>/escalate', methods=['POST'])
@login_required()
def escalate(blocker_id):
    b = _blocker_or_404(blocker_id)
    # FR-BLK-06: the department manager alone escalates.
    if not core.is_dept_manager_of(g.membership, b['department_id']) or b['status'] != 'OPEN':
        flash(t('not_allowed'))
        return _redirect_back()
    ex("UPDATE task_blockers SET status='ESCALATED', escalated_at=? WHERE id=?",
       (now(), blocker_id))
    log('TASK', b['task_id'], b['task_title'], 'BLOCKER_ESCALATED', b['description'])
    # Decision 5: no seventh notification event — the CEO sees it in task details.
    commit()
    flash(t('saved'))
    return _redirect_back()


@bp.route('/blockers/<int:blocker_id>/decision', methods=['POST'])
@login_required(role=ROLE_CEO)
def ceo_decision(blocker_id):
    b = _blocker_or_404(blocker_id)
    note = (request.form.get('note') or '').strip()
    if b['status'] != 'ESCALATED' or not note:
        flash(t('required_fields'))
        return _redirect_back(b['task_id'])
    ex("""UPDATE task_blockers SET ceo_decision_note=?, ceo_decided_by_membership_id=?,
          ceo_decided_at=? WHERE id=?""", (note, g.membership['id'], now(), blocker_id))
    log('TASK', b['task_id'], b['task_title'], 'BLOCKER', t('ceo_decision') + ': ' + note)
    commit()
    flash(t('saved'))
    return _redirect_back(b['task_id'])


@bp.route('/blockers/<int:blocker_id>/record-action', methods=['POST'])
@login_required()
def record_action(blocker_id):
    b = _blocker_or_404(blocker_id)
    if not core.is_dept_manager_of(g.membership, b['department_id']):
        flash(t('not_allowed'))
        return _redirect_back()
    ex('UPDATE task_blockers SET resolution_note=? WHERE id=?',
       (request.form.get('note') or '', blocker_id))
    log('TASK', b['task_id'], b['task_title'], 'BLOCKER',
        (request.form.get('note') or ''))
    commit()
    flash(t('saved'))
    return _redirect_back()


@bp.route('/blockers/<int:blocker_id>/resolve', methods=['POST'])
@login_required()
def resolve(blocker_id):
    """Resolve + resume task. For an escalated blocker this requires a recorded
    CEO decision first (FR-BLK-08, decision 3)."""
    b = _blocker_or_404(blocker_id)
    m = g.membership
    if not core.is_dept_manager_of(m, b['department_id']):
        flash(t('not_allowed'))
        return _redirect_back()
    if b['status'] == 'ESCALATED' and not b['ceo_decision_note']:
        flash(t('await_ceo_decision'))
        return _redirect_back()
    note = request.form.get('note') or b['resolution_note'] or ''
    ex("""UPDATE task_blockers SET status='RESOLVED', resolution_note=?,
          resolved_by_membership_id=?, resolved_at=? WHERE id=?""",
       (note, m['id'], now(), blocker_id))
    task = get_task(m['company_id'], b['task_id'])
    if task and task['status'] == 'BLOCKED':
        apply_status(task, 'IN_PROGRESS', m)
    log('TASK', b['task_id'], b['task_title'], 'BLOCKER_RESOLVED', note)
    commit()
    flash(t('saved'))
    return _redirect_back()


# -------------------------------------------------------------- attachments

def _can_attach(m, task):
    if task['status'] == 'COMPLETED' or task['deleted_at']:
        return False
    if m['role'] == ROLE_CEO:
        return True
    if m['role'] == ROLE_MGR:
        return core.is_dept_manager_of(m, task['department_id'])
    return is_task_assignee(m, task)


@bp.route('/tasks/<int:task_id>/attach', methods=['POST'])
@login_required()
def attach(task_id):
    task = _task_or_404(task_id)
    m = g.membership
    if not _can_attach(m, task):
        flash(t('not_allowed'))
        return _redirect_back(task_id)
    files = request.files.getlist('files')
    allowed = current_app.config['ALLOWED_EXTENSIONS']
    saved_any = False
    for f in files:
        if not f or not f.filename:
            continue
        exten = f.filename.rsplit('.', 1)[-1].lower() if '.' in f.filename else ''
        if exten not in allowed:
            flash(t('file_type_not_allowed'))
            continue
        key = uuid.uuid4().hex + '.' + exten
        size = storage.save(f, key)
        ex("""INSERT INTO task_attachments
              (task_id, uploaded_by_membership_id, storage_key, original_filename,
               mime_type, size_bytes) VALUES (?,?,?,?,?,?)""",
           (task_id, m['id'], key, f.filename, f.mimetype, size))
        saved_any = True
    if saved_any:
        commit()
        flash(t('saved'))
    return _redirect_back(task_id)


@bp.route('/attachments/<int:att_id>/download')
@login_required()
def download(att_id):
    """FR-ATT-05: files are never public; access is granted only after the
    server verifies the user can access the linked task."""
    a = q('SELECT * FROM task_attachments WHERE id=? AND deleted_at IS NULL',
          (att_id,), one=True)
    if not a:
        abort(404)
    task = get_task(g.membership['company_id'], a['task_id'], include_deleted=True)
    if not task or not can_view_task(g.membership, task):
        abort(404)
    return storage.download_response(a['storage_key'], a['original_filename'])


@bp.route('/attachments/<int:att_id>/delete', methods=['POST'])
@login_required()
def delete_attachment(att_id):
    a = q('SELECT * FROM task_attachments WHERE id=? AND deleted_at IS NULL',
          (att_id,), one=True)
    if not a:
        abort(404)
    task = get_task(g.membership['company_id'], a['task_id'])
    m = g.membership
    own_before_submit = (a['uploaded_by_membership_id'] == m['id']
                         and task and task['status'] in ('NEW', 'IN_PROGRESS', 'BLOCKED'))
    admin = task and can_edit_task(m, task)
    if not (own_before_submit or admin):
        flash(t('not_allowed'))
        return _redirect_back(a['task_id'])
    ex('UPDATE task_attachments SET deleted_at=? WHERE id=?', (now(), att_id))
    commit()
    flash(t('saved'))
    return _redirect_back(a['task_id'])


# -------------------------------------------------------------- soft delete

@bp.route('/tasks/<int:task_id>/delete', methods=['POST'])
@login_required()
def soft_delete(task_id):
    task = _task_or_404(task_id)
    m = g.membership
    if task['status'] == 'COMPLETED':  # completed tasks are never deleted
        flash(t('completed_final'))
        return _redirect_back(task_id)
    if not can_delete_task(m, task):
        flash(t('not_allowed'))
        return _redirect_back(task_id)
    reason = request.form.get('reason') or ''
    ex("""UPDATE tasks SET deleted_at=?, deleted_by_membership_id=?, delete_reason=?
          WHERE id=?""", (now(), m['id'], reason, task_id))
    log('TASK', task_id, task['title'], 'SOFT_DELETED', reason)
    commit()
    flash(t('saved'))
    if m['role'] == ROLE_CEO:
        return redirect(url_for('ceo.department_detail', dept_id=task['department_id']))
    return redirect(url_for('mgr.dept_tasks'))


# ------------------------------------------------- notifications & activity

@bp.route('/notifications')
@login_required()
def notifications():
    tab = request.args.get('tab', 'unread')
    cond = 'AND read_at IS NULL' if tab == 'unread' else ''
    rows = q(f"""SELECT * FROM notifications WHERE recipient_membership_id=? {cond}
                 ORDER BY id DESC LIMIT 100""", (g.membership['id'],))
    return render_template('notifications.html', rows=rows, tab=tab)


@bp.route('/notifications/read-all', methods=['POST'])
@login_required()
def read_all():
    ex('UPDATE notifications SET read_at=? WHERE recipient_membership_id=? AND read_at IS NULL',
       (now(), g.membership['id']))
    commit()
    return redirect(url_for('tasks.notifications', tab='all'))


@bp.route('/activity')
@login_required()
def activity():
    m = g.membership
    if m['role'] == ROLE_MEMBER:
        flash(t('not_allowed'))
        return redirect(url_for('index'))
    args = [m['company_id']]
    cond = 'al.company_id=?'
    dept_id = None
    if m['role'] == ROLE_MGR:
        d = dept_of_manager(m)
        if not d:
            return redirect(url_for('index'))
        dept_id = d['id']
    else:
        dept_id = request.args.get('dept', type=int) or None
    if dept_id:
        cond += """ AND al.entity_type='TASK' AND al.entity_id IN
                    (SELECT id FROM tasks WHERE department_id=?)"""
        args.append(dept_id)
    actor = request.args.get('actor', type=int)
    if actor:
        cond += ' AND al.actor_membership_id=?'
        args.append(actor)
    action = request.args.get('action')
    if action:
        cond += ' AND al.action=?'
        args.append(action)
    period = request.args.get('period')
    since = {'today': today(), 'week': days_ago(7), 'month': days_ago(30)}.get(period)
    if since:
        cond += ' AND al.created_at >= ?'
        args.append(since)
    rows = q(f"""SELECT al.*, u.full_name AS actor_name FROM activity_logs al
                 JOIN company_memberships cm ON cm.id = al.actor_membership_id
                 JOIN users u ON u.id = cm.user_id
                 WHERE {cond} ORDER BY al.id DESC LIMIT 200""", args)
    depts = q('SELECT * FROM departments WHERE company_id=? AND is_active=1',
              (m['company_id'],)) if m['role'] == ROLE_CEO else []
    actors = q("""SELECT cm.id, u.full_name FROM company_memberships cm
                  JOIN users u ON u.id = cm.user_id
                  WHERE cm.company_id=? AND cm.status='ACTIVE'""", (m['company_id'],))
    actions = ['TASK_CREATED', 'TASK_UPDATED', 'STATUS_CHANGED', 'TASK_REASSIGNED',
               'SOFT_DELETED', 'BLOCKER', 'BLOCKER_ESCALATED', 'BLOCKER_RESOLVED',
               'SUBMITTED', 'APPROVED', 'RETURNED']
    return render_template('activity.html', rows=rows, depts=depts, actors=actors,
                           actions=actions)
