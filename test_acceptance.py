# -*- coding: utf-8 -*-
"""ClearOps — automated acceptance tests against PRD section 12 (AC-01..AC-19).
Run:  py test_acceptance.py
Against Postgres: set CLEAROPS_TEST_DATABASE_URL to a *throwaway* database
(the tests drop and recreate every ClearOps table in it).
"""
import os
import tempfile
import unittest

os.environ['CLEAROPS_SECRET'] = 'test'

from clearops import create_app
from clearops.db import q, ex, commit, now, drop_all, init_db
from werkzeug.security import generate_password_hash

TMP = os.path.join(tempfile.gettempdir(), 'clearops_test.db')
PG_URL = os.environ.get('CLEAROPS_TEST_DATABASE_URL')


class ClearOpsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.path.exists(TMP):
            os.remove(TMP)
        cls.app = create_app({'DATABASE': TMP, 'DATABASE_URL': PG_URL,
                              'BLOB_STORAGE': False, 'TESTING': True})
        if PG_URL:
            drop_all(cls.app)
            init_db(cls.app)
        with cls.app.app_context():
            cls._fixture()

    @classmethod
    def _fixture(cls):
        def user(email, name):
            return ex('INSERT INTO users (email, full_name, password_hash) VALUES (?,?,?)',
                      (email, name, generate_password_hash('pass12345')))

        cls.c1 = ex("INSERT INTO companies (name, slug, setup_done) VALUES ('شركة 1','c-one',1)")
        cls.c2 = ex("INSERT INTO companies (name, slug, setup_done) VALUES ('شركة 2','c-two',1)")

        def mem(cid, uid, role, status='ACTIVE'):
            return ex("""INSERT INTO company_memberships (company_id, user_id, role, status, joined_at)
                         VALUES (?,?,?,?,?)""", (cid, uid, role, status, now()))

        cls.ceo = mem(cls.c1, user('ceo@t.sa', 'المدير'), 'CEO')
        cls.mgr = mem(cls.c1, user('mgr@t.sa', 'مديرة القسم'), 'DEPARTMENT_MANAGER')
        cls.mgr2 = mem(cls.c1, user('mgr2@t.sa', 'مدير قسم آخر'), 'DEPARTMENT_MANAGER')
        cls.member = mem(cls.c1, user('m1@t.sa', 'عضو'), 'TEAM_MEMBER')
        cls.member2 = mem(cls.c1, user('m2@t.sa', 'عضو آخر'), 'TEAM_MEMBER')
        cls.ceo2 = mem(cls.c2, user('ceo2@t.sa', 'مدير شركة أخرى'), 'CEO')
        # invited member must have no access (AC-01)
        cls.invited = mem(cls.c1, user('inv@t.sa', 'مدعو'), 'TEAM_MEMBER', 'INVITED')

        cls.d1 = ex("INSERT INTO departments (company_id, name, manager_membership_id) VALUES (?,?,?)",
                    (cls.c1, 'التصميم', cls.mgr))
        cls.d2 = ex("INSERT INTO departments (company_id, name, manager_membership_id) VALUES (?,?,?)",
                    (cls.c1, 'الإعلام', cls.mgr2))
        for d, m in ((cls.d1, cls.mgr), (cls.d1, cls.member), (cls.d1, cls.member2),
                     (cls.d2, cls.mgr2)):
            ex('INSERT INTO department_memberships (department_id, company_membership_id) VALUES (?,?)',
               (d, m))
        commit()

    # ------------------------------------------------------------ helpers
    def client_as(self, email):
        c = self.app.test_client()
        r = c.post('/login', data={'email': email, 'password': 'pass12345'},
                   follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        return c

    def task_status(self, tid):
        with self.app.app_context():
            return q('SELECT status, deleted_at FROM tasks WHERE id=?', (tid,), one=True)

    def mk_task(self, assignee=None, dept=None, status='NEW'):
        with self.app.app_context():
            tid = ex("""INSERT INTO tasks (company_id, department_id, created_by_membership_id,
                        title, priority, status) VALUES (?,?,?,?,?,?)""",
                     (self.c1, dept or self.d1, self.ceo, 'مهمة اختبار', 'MEDIUM', status))
            if assignee:
                ex("""INSERT INTO task_assignments (task_id, company_membership_id,
                      assigned_by_membership_id) VALUES (?,?,?)""", (tid, assignee, self.ceo))
            commit()
            return tid

    # ---------------------------------------------------------------- AC-01
    def test_ac01_no_self_registration_and_invited_no_access(self):
        c = self.app.test_client()
        r = c.get('/register')
        self.assertEqual(r.status_code, 404)
        r = c.post('/login', data={'email': 'inv@t.sa', 'password': 'pass12345'},
                   follow_redirects=True)
        self.assertIn('غير مفعّل'.encode(), r.data)

    # ---------------------------------------------------------- AC-02/03
    def test_ac02_03_create_task_dept_first(self):
        c = self.client_as('ceo@t.sa')
        # without department → rejected
        r = c.post('/tasks/new', data={'title': 'بلا قسم'}, follow_redirects=True)
        self.assertIn('أكمل الحقول'.encode(), r.data)
        # unassigned task → NEW + manager notified
        r = c.post('/tasks/new', data={'department_id': self.d1, 'title': 'غير موزعة'},
                   follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        with self.app.app_context():
            tk = q("SELECT * FROM tasks WHERE title='غير موزعة'", one=True)
            self.assertEqual(tk['status'], 'NEW')
            n = q("""SELECT * FROM notifications WHERE recipient_membership_id=?
                     AND event_type='TASK_NEW_FOR_DEPT'""", (self.mgr,))
            self.assertTrue(len(n) >= 1)
        # assigned task → assignee + manager notified
        c.post('/tasks/new', data={'department_id': self.d1, 'title': 'موزعة',
                                   'assignee_id': self.member}, follow_redirects=True)
        with self.app.app_context():
            n1 = q("""SELECT * FROM notifications WHERE recipient_membership_id=?
                      AND event_type='TASK_ASSIGNED'""", (self.member,))
            n2 = q("""SELECT * FROM notifications WHERE recipient_membership_id=?
                      AND event_type='TASK_ASSIGNED'""", (self.mgr,))
            self.assertTrue(len(n1) >= 1 and len(n2) >= 1)

    # ---------------------------------------------------------------- AC-04
    def test_ac04_member_cannot_complete_directly(self):
        tid = self.mk_task(assignee=self.member, status='IN_PROGRESS')
        c = self.client_as('m1@t.sa')
        c.post(f'/tasks/{tid}/status', data={'to': 'COMPLETED'})
        self.assertEqual(self.task_status(tid)['status'], 'IN_PROGRESS')

    # ------------------------------------------------------------ AC-05/06
    def test_ac05_06_return_needs_reason_and_only_right_manager_approves(self):
        tid = self.mk_task(assignee=self.member, status='IN_PROGRESS')
        cm = self.client_as('m1@t.sa')
        cm.post(f'/tasks/{tid}/submit', data={'note': 'تم'})
        self.assertEqual(self.task_status(tid)['status'], 'PENDING_APPROVAL')
        # member cannot approve his own task
        cm.post(f'/tasks/{tid}/approve')
        self.assertEqual(self.task_status(tid)['status'], 'PENDING_APPROVAL')
        # CEO does not approve in MVP (AC-06)
        cc = self.client_as('ceo@t.sa')
        cc.post(f'/tasks/{tid}/approve')
        self.assertEqual(self.task_status(tid)['status'], 'PENDING_APPROVAL')
        # manager of ANOTHER department cannot approve
        cm2 = self.client_as('mgr2@t.sa')
        cm2.post(f'/tasks/{tid}/approve')
        self.assertEqual(self.task_status(tid)['status'], 'PENDING_APPROVAL')
        # return without reason → rejected (AC-05)
        cmgr = self.client_as('mgr@t.sa')
        cmgr.post(f'/tasks/{tid}/return', data={'reason': ''})
        self.assertEqual(self.task_status(tid)['status'], 'PENDING_APPROVAL')
        # return with reason → IN_PROGRESS + member notified + logged
        cmgr.post(f'/tasks/{tid}/return', data={'reason': 'الصور بدقة منخفضة'})
        self.assertEqual(self.task_status(tid)['status'], 'IN_PROGRESS')
        with self.app.app_context():
            n = q("""SELECT * FROM notifications WHERE recipient_membership_id=?
                     AND event_type='APPROVAL_RETURNED'""", (self.member,))
            self.assertTrue(len(n) >= 1)
            a = q("""SELECT * FROM activity_logs WHERE entity_id=? AND action='RETURNED'""",
                  (tid,))
            self.assertTrue(len(a) >= 1)
        # resubmit and approve by the right manager
        cm.post(f'/tasks/{tid}/submit', data={})
        cmgr.post(f'/tasks/{tid}/approve')
        self.assertEqual(self.task_status(tid)['status'], 'COMPLETED')

    # ---------------------------------------------------------------- AC-07
    def test_ac07_completed_is_final(self):
        tid = self.mk_task(assignee=self.member, status='IN_PROGRESS')
        cm = self.client_as('m1@t.sa')
        cm.post(f'/tasks/{tid}/submit', data={})
        cmgr = self.client_as('mgr@t.sa')
        cmgr.post(f'/tasks/{tid}/approve')
        self.assertEqual(self.task_status(tid)['status'], 'COMPLETED')
        # no reopening, no deletion, no edits
        cmgr.post(f'/tasks/{tid}/status', data={'to': 'IN_PROGRESS'})
        self.assertEqual(self.task_status(tid)['status'], 'COMPLETED')
        cmgr.post(f'/tasks/{tid}/delete', data={})
        self.assertIsNone(self.task_status(tid)['deleted_at'])
        cc = self.client_as('ceo@t.sa')
        cc.post(f'/tasks/{tid}/delete', data={})
        self.assertIsNone(self.task_status(tid)['deleted_at'])

    # ---------------------------------------------------------------- AC-08
    def test_ac08_soft_delete(self):
        tid = self.mk_task(assignee=self.member, status='IN_PROGRESS')
        # member never deletes (AC-19 too)
        cm = self.client_as('m1@t.sa')
        cm.post(f'/tasks/{tid}/delete', data={})
        self.assertIsNone(self.task_status(tid)['deleted_at'])
        # manager of his own department deletes (soft)
        cmgr = self.client_as('mgr@t.sa')
        cmgr.post(f'/tasks/{tid}/delete', data={'reason': 'مكررة'})
        st = self.task_status(tid)
        self.assertIsNotNone(st['deleted_at'])
        with self.app.app_context():
            row = q('SELECT * FROM tasks WHERE id=?', (tid,), one=True)
            self.assertIsNotNone(row)  # still in DB
            a = q("SELECT * FROM activity_logs WHERE entity_id=? AND action='SOFT_DELETED'", (tid,))
            self.assertTrue(len(a) >= 1)
        # hidden from the member list screens
        r = cm.get('/me/tasks?tab=current')
        self.assertNotIn(b'>%d<' % tid, r.data)

    # ---------------------------------------------------------------- AC-09
    def test_ac09_department_scoping(self):
        tid_other = self.mk_task(dept=self.d2)
        # manager of d1 cannot open a d2 task
        cmgr = self.client_as('mgr@t.sa')
        r = cmgr.get(f'/tasks/{tid_other}')
        self.assertEqual(r.status_code, 404)
        # member of d1 cannot open a d2 task either
        cm = self.client_as('m1@t.sa')
        r = cm.get(f'/tasks/{tid_other}')
        self.assertEqual(r.status_code, 404)

    # ---------------------------------------------------------------- AC-10
    def test_ac10_company_isolation(self):
        tid = self.mk_task()
        c2 = self.client_as('ceo2@t.sa')
        r = c2.get(f'/tasks/{tid}')
        self.assertEqual(r.status_code, 404)

    # ------------------------------------------------------- AC-11/12/13
    def test_ac11_12_13_blockers_and_escalation(self):
        tid = self.mk_task(assignee=self.member, status='IN_PROGRESS')
        cm = self.client_as('m1@t.sa')
        # description required
        cm.post(f'/tasks/{tid}/blocker', data={'description': ''})
        self.assertEqual(self.task_status(tid)['status'], 'IN_PROGRESS')
        cm.post(f'/tasks/{tid}/blocker', data={'description': 'بانتظار ملف المصدر'})
        self.assertEqual(self.task_status(tid)['status'], 'BLOCKED')
        with self.app.app_context():
            b = q('SELECT * FROM task_blockers WHERE task_id=? ORDER BY id DESC', (tid,), one=True)
            self.assertEqual(b['status'], 'OPEN')
            n = q("""SELECT * FROM notifications WHERE recipient_membership_id=?
                     AND event_type='BLOCKER_REPORTED'""", (self.mgr,))
            self.assertTrue(len(n) >= 1)
        bid = b['id']
        # member cannot escalate (AC-11)
        cm.post(f'/blockers/{bid}/escalate')
        with self.app.app_context():
            self.assertEqual(q('SELECT status FROM task_blockers WHERE id=?', (bid,), one=True)['status'], 'OPEN')
        # manager escalates
        cmgr = self.client_as('mgr@t.sa')
        cmgr.post(f'/blockers/{bid}/escalate')
        with self.app.app_context():
            self.assertEqual(q('SELECT status FROM task_blockers WHERE id=?', (bid,), one=True)['status'], 'ESCALATED')
        # manager cannot resume before the CEO decision (AC-12)
        cmgr.post(f'/blockers/{bid}/resolve', data={'note': 'سنحاول'})
        self.assertEqual(self.task_status(tid)['status'], 'BLOCKED')
        # CEO records a decision only
        cc = self.client_as('ceo@t.sa')
        cc.post(f'/blockers/{bid}/decision', data={'note': 'استخدموا الشعار المؤقت'})
        self.assertEqual(self.task_status(tid)['status'], 'BLOCKED')  # decision ≠ resume
        # manager records the action and resumes → RESOLVED + IN_PROGRESS
        cmgr.post(f'/blockers/{bid}/resolve', data={'note': 'طبّقنا قرار المدير'})
        self.assertEqual(self.task_status(tid)['status'], 'IN_PROGRESS')
        with self.app.app_context():
            b = q('SELECT * FROM task_blockers WHERE id=?', (bid,), one=True)
            self.assertEqual(b['status'], 'RESOLVED')          # AC-13: three states
            self.assertTrue(b['ceo_decision_note'])
            self.assertTrue(b['resolution_note'])

    # ---------------------------------------------------------------- AC-14
    def test_ac14_submission_without_attachments(self):
        tid = self.mk_task(assignee=self.member, status='IN_PROGRESS')
        cm = self.client_as('m1@t.sa')
        cm.post(f'/tasks/{tid}/submit', data={})
        self.assertEqual(self.task_status(tid)['status'], 'PENDING_APPROVAL')
        # anonymous download must be rejected
        anon = self.app.test_client()
        r = anon.get('/attachments/1/download')
        self.assertIn(r.status_code, (302, 404))

    # ---------------------------------------------------------------- AC-15
    def test_ac15_six_notification_events_only(self):
        with self.app.app_context():
            types = {r['event_type'] for r in q('SELECT DISTINCT event_type FROM notifications')}
        allowed = {'TASK_NEW_FOR_DEPT', 'TASK_ASSIGNED', 'TASK_SUBMITTED',
                   'BLOCKER_REPORTED', 'APPROVAL_APPROVED', 'APPROVAL_RETURNED',
                   'TASK_REASSIGNED'}
        self.assertTrue(types.issubset(allowed), types)

    # ---------------------------------------------------------------- AC-16
    def test_ac16_activity_log_actions(self):
        with self.app.app_context():
            acts = {r['action'] for r in q('SELECT DISTINCT action FROM activity_logs')}
        allowed = {'TASK_CREATED', 'TASK_UPDATED', 'STATUS_CHANGED', 'TASK_REASSIGNED',
                   'SOFT_DELETED', 'BLOCKER', 'BLOCKER_ESCALATED', 'BLOCKER_RESOLVED',
                   'SUBMITTED', 'APPROVED', 'RETURNED'}
        self.assertTrue(acts.issubset(allowed), acts)

    # ---------------------------------------------------------------- AC-17
    def test_ac17_rtl_and_ltr(self):
        c = self.client_as('ceo@t.sa')
        r = c.get('/dashboard')
        self.assertIn(b'dir="rtl"', r.data)
        c.get('/lang/en')
        r = c.get('/dashboard')
        self.assertIn(b'dir="ltr"', r.data)
        c.get('/lang/ar')

    # ---------------------------------------------------------------- AC-19
    def test_ac19_member_ui_has_no_admin_buttons(self):
        tid = self.mk_task(assignee=self.member, status='PENDING_APPROVAL')
        cm = self.client_as('m1@t.sa')
        r = cm.get(f'/tasks/{tid}')
        self.assertNotIn('اعتماد المهمة'.encode(), r.data)
        self.assertNotIn('حذف مهمة'.encode(), r.data)
        r = cm.get('/me/department-tasks')
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('btn btn-primary'.encode(), r.data)  # not a single action button

    # ------------------------------------------------- member cannot create
    def test_member_cannot_create_task(self):
        cm = self.client_as('m1@t.sa')
        before = self._count_tasks()
        cm.post('/tasks/new', data={'department_id': self.d1, 'title': 'ممنوعة'},
                follow_redirects=True)
        self.assertEqual(self._count_tasks(), before)

    def _count_tasks(self):
        with self.app.app_context():
            return q('SELECT COUNT(*) AS n FROM tasks', one=True)['n']

    # ----------------------------------- 2026-12-04 fixes (user bug report)
    def test_self_assigned_task_ceo_approves(self):
        """A manager never approves his own work; when he is himself the
        assignee, the CEO decides instead, so the task is never stuck."""
        tid = self.mk_task(assignee=self.mgr, dept=self.d1, status='PENDING_APPROVAL')
        cmgr = self.client_as('mgr@t.sa')
        cmgr.post(f'/tasks/{tid}/approve')
        self.assertEqual(self.task_status(tid)['status'], 'PENDING_APPROVAL')
        cc = self.client_as('ceo@t.sa')
        cc.post(f'/tasks/{tid}/approve')
        self.assertEqual(self.task_status(tid)['status'], 'COMPLETED')

    def test_self_assigned_task_other_company_ceo_cannot_approve(self):
        tid = self.mk_task(assignee=self.mgr, dept=self.d1, status='PENDING_APPROVAL')
        cc2 = self.client_as('ceo2@t.sa')
        cc2.post(f'/tasks/{tid}/approve')
        self.assertEqual(self.task_status(tid)['status'], 'PENDING_APPROVAL')

    def test_cannot_start_unassigned_task(self):
        """A manager/CEO can no longer force an unassigned NEW task straight
        to IN_PROGRESS, where it would vanish from the "unassigned" filter
        with nobody actually working it."""
        tid = self.mk_task(assignee=None, dept=self.d1, status='NEW')
        cc = self.client_as('ceo@t.sa')
        cc.post(f'/tasks/{tid}/status', data={'to': 'IN_PROGRESS'})
        self.assertEqual(self.task_status(tid)['status'], 'NEW')
        cmgr = self.client_as('mgr@t.sa')
        cmgr.post(f'/tasks/{tid}/status', data={'to': 'IN_PROGRESS'})
        self.assertEqual(self.task_status(tid)['status'], 'NEW')

    def test_reassigning_an_unassigned_task_starts_it(self):
        """Assigning someone to a NEW task starts it in one step (section 5:
        "مدير القسم عند الإسناد")."""
        tid = self.mk_task(assignee=None, dept=self.d1, status='NEW')
        cmgr = self.client_as('mgr@t.sa')
        cmgr.post(f'/tasks/{tid}/reassign', data={'assignee_id': self.member})
        self.assertEqual(self.task_status(tid)['status'], 'IN_PROGRESS')

    def test_manager_invites_member_to_own_department(self):
        cmgr = self.client_as('mgr@t.sa')
        r = cmgr.post('/dept/members/invite',
                      data={'email': 'newbie@t.sa', 'full_name': 'جديد'}, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        with self.app.app_context():
            inv = q("""SELECT cm.* FROM company_memberships cm JOIN users u ON u.id=cm.user_id
                       WHERE u.email='newbie@t.sa'""", one=True)
            self.assertIsNotNone(inv)
            self.assertEqual(inv['role'], 'TEAM_MEMBER')
            self.assertEqual(inv['invite_department_id'], self.d1)
            self.assertEqual(inv['status'], 'INVITED')

    def test_member_cannot_invite(self):
        cm = self.client_as('m1@t.sa')
        cm.post('/dept/members/invite', data={'email': 'blocked@t.sa'}, follow_redirects=True)
        with self.app.app_context():
            self.assertIsNone(q('SELECT 1 FROM users WHERE email=?', ('blocked@t.sa',), one=True))

    def test_manager_can_create_project_member_cannot(self):
        cmgr = self.client_as('mgr@t.sa')
        cmgr.post('/projects/new', data={'name': 'مشروع المدير'}, follow_redirects=True)
        with self.app.app_context():
            p = q("SELECT * FROM projects WHERE name='مشروع المدير'", one=True)
            self.assertIsNotNone(p)
            self.assertEqual(p['created_by_membership_id'], self.mgr)
        cm = self.client_as('m1@t.sa')
        before = self._count_projects()
        cm.post('/projects/new', data={'name': 'ممنوع'}, follow_redirects=True)
        self.assertEqual(self._count_projects(), before)

    def _count_projects(self):
        with self.app.app_context():
            return q('SELECT COUNT(*) AS n FROM projects', one=True)['n']

    def test_manager_with_no_department_sees_a_page_not_a_redirect_loop(self):
        """Found live: a manager-role account that manages no department
        (e.g. after reassignment) used to bounce forever between index()
        and mgr.dashboard()."""
        with self.app.app_context():
            stray = ex("""INSERT INTO company_memberships
                          (company_id, user_id, role, status, joined_at)
                          VALUES (?,?,?,?,?)""",
                       (self.c1, user_id := ex(
                           "INSERT INTO users (email, full_name, password_hash) VALUES (?,?,?)",
                           ('stray@t.sa', 'بلا قسم', generate_password_hash('pass12345'))),
                        'DEPARTMENT_MANAGER', 'ACTIVE', now()))
            commit()
        c = self.client_as('stray@t.sa')
        r = c.get('/dept/dashboard')
        self.assertEqual(r.status_code, 200)
        self.assertIn('لا يوجد قسم'.encode(), r.data)

    def test_manager_of_two_departments(self):
        """is_dept_manager_of must check every department a manager runs,
        not only the one dept_of_manager currently points at (bug found live:
        a manager of two departments was locked out of the second one)."""
        with self.app.app_context():
            d3 = ex("""INSERT INTO departments (company_id, name, manager_membership_id)
                       VALUES (?,?,?)""", (self.c1, 'قسم ثالث', self.mgr))
            commit()
        tid = self.mk_task(assignee=self.member, dept=d3, status='PENDING_APPROVAL')
        cmgr = self.client_as('mgr@t.sa')
        cmgr.post(f'/tasks/{tid}/approve')
        self.assertEqual(self.task_status(tid)['status'], 'COMPLETED')
        r = cmgr.get(f'/dept/switch/{d3}', follow_redirects=True)
        self.assertEqual(r.status_code, 200)

    def test_turbo_form_rerender_gets_422(self):
        c = self.app.test_client()
        bad = {'email': 'ceo@t.sa', 'password': 'wrong'}
        turbo = {'Accept': 'text/vnd.turbo-stream.html, text/html, application/xhtml+xml'}
        self.assertEqual(c.post('/login', data=bad, headers=turbo).status_code, 422)
        self.assertEqual(c.post('/login', data=bad).status_code, 200)   # plain browsers unchanged
        ok = {'email': 'ceo@t.sa', 'password': 'pass12345'}
        self.assertEqual(c.post('/login', data=ok, headers=turbo).status_code, 302)

    # ------------------------------------------------- in-app assistant
    # No real API call is made: the Claude client is replaced by a fake.

    def _with_env(self, **values):
        old = {k: os.environ.get(k) for k in values}

        def restore():
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        os.environ.update(values)
        self.addCleanup(restore)

    def _context_for(self, membership_id):
        from flask import g
        from clearops import assistant
        with self.app.test_request_context():
            m = q('SELECT * FROM company_memberships WHERE id=?', (membership_id,), one=True)
            g.user = q('SELECT * FROM users WHERE id=?', (m['user_id'],), one=True)
            return assistant.build_context(m)

    def test_assistant_hidden_without_api_key(self):
        os.environ.pop('ANTHROPIC_API_KEY', None)
        c = self.client_as('m1@t.sa')
        self.assertEqual(c.get('/assistant/').status_code, 302)
        self.assertEqual(c.post('/assistant/ask', json={'question': 'x'}).status_code, 404)
        self.assertNotIn('/assistant/'.encode(), c.get('/me/').data)

    def test_assistant_context_is_scoped_and_redacted(self):
        with self.app.app_context():
            ex("""INSERT INTO tasks (company_id, department_id, created_by_membership_id, title)
                  VALUES (?,?,?,?)""", (self.c1, self.d1, self.ceo, 'سر-قسم-التصميم'))
            ex("""INSERT INTO tasks (company_id, department_id, created_by_membership_id, title)
                  VALUES (?,?,?,?)""", (self.c1, self.d2, self.ceo, 'سر-قسم-الإعلام'))
            deleted = ex("""INSERT INTO tasks (company_id, department_id, created_by_membership_id,
                            title, deleted_at) VALUES (?,?,?,?,?)""",
                         (self.c1, self.d1, self.ceo, 'مهمة-محذوفة', now()))
            ex("UPDATE company_memberships SET invite_token='tok-SECRET-123' WHERE id=?",
               (self.invited,))
            commit()
            member, mgr2, ceo, ceo2 = (self._context_for(x) for x in
                                       (self.member, self.mgr2, self.ceo, self.ceo2))
        self.assertIn('سر-قسم-التصميم', member)
        self.assertNotIn('سر-قسم-الإعلام', member)          # other department
        self.assertIn('سر-قسم-الإعلام', mgr2)
        self.assertNotIn('سر-قسم-التصميم', mgr2)
        self.assertIn('سر-قسم-التصميم', ceo)
        self.assertIn('سر-قسم-الإعلام', ceo)
        self.assertNotIn('سر-قسم-التصميم', ceo2)            # other company
        for ctx in (member, mgr2, ceo, ceo2):
            self.assertNotIn('مهمة-محذوفة', ctx)            # soft-deleted
            self.assertNotIn('@t.sa', ctx)                  # emails
            self.assertNotIn('tok-SECRET-123', ctx)         # invitation tokens
            self.assertNotIn('scrypt', ctx)                 # password hashes
            self.assertNotIn('pbkdf2', ctx)

    def test_assistant_answer_refusal_and_daily_limit(self):
        from types import SimpleNamespace as NS
        from clearops import assistant
        self._with_env(ANTHROPIC_API_KEY='test-key', CLEAROPS_ASSISTANT_DAILY_LIMIT='2')
        calls = []
        replies = [NS(stop_reason='end_turn', content=[NS(type='text', text='لا توجد مهام متأخرة.')]),
                   NS(stop_reason='refusal', content=[])]

        def create(**kwargs):
            calls.append(kwargs)
            return replies[len(calls) - 1]
        fake = NS(beta=NS(messages=NS(create=create)))
        original = assistant._client
        assistant._client = lambda: fake
        self.addCleanup(setattr, assistant, '_client', original)

        c = self.client_as('m2@t.sa')
        self.assertEqual(c.get('/assistant/').status_code, 200)
        r = c.post('/assistant/ask', json={'question': 'ما المتأخر؟'}).get_json()
        self.assertTrue(r['ok'])
        self.assertEqual(r['answer'], 'لا توجد مهام متأخرة.')
        sent = calls[0]
        self.assertEqual(sent['model'], 'claude-opus-5-5')
        self.assertNotIn('tools', sent)                     # read-only: no tools at all
        self.assertNotIn('@t.sa', str(sent['system']))
        r = c.post('/assistant/ask', json={'question': 'سؤال ثانٍ'}).get_json()
        self.assertFalse(r['ok'])                           # refusal → friendly message
        r = c.post('/assistant/ask', json={'question': 'سؤال ثالث'})
        self.assertEqual(r.status_code, 429)                # daily limit reached
        self.assertEqual(len(calls), 2)


if __name__ == '__main__':
    unittest.main(verbosity=2)
