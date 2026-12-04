# -*- coding: utf-8 -*-
"""ClearOps — seeding.

create_company(): the platform-owner flow (FR-AUTH-03): company + first CEO
invitation, returns the activation link.

seed_demo(): a demo company populated with the sample data of the approved
28 screens (منصور، سارة، فهد، ريم، خالد، نورة، لينا، عمر؛ أقسام التصميم
والإعلام والمالية والإدارة؛ مشاريع حملة الشتاء وتقرير الربع الرابع وتجديد
الهوية). Dates are relative to today so overdue/blocked states stay true."""
import os
import secrets
from datetime import datetime, timedelta, date
from werkzeug.security import generate_password_hash
from flask import current_app
from .db import get_db, q, ex, commit, now

DEMO_PASSWORD = 'demo1234'


BASE_URL = os.environ.get('CLEAROPS_BASE_URL', 'http://127.0.0.1:5000').rstrip('/')


def _d(offset):
    return (date.today() + timedelta(days=offset)).isoformat()


def _ago(minutes):
    return (datetime.now() - timedelta(minutes=minutes)).strftime('%Y-%m-%d %H:%M:%S')


def create_company(name, slug, ceo_email, ceo_name):
    cid = ex('INSERT INTO companies (name, slug, default_locale) VALUES (?,?,?)',
             (name, slug, 'ar'))
    uid = ex('INSERT INTO users (email, full_name) VALUES (?,?)',
             (ceo_email.lower(), ceo_name))
    token = secrets.token_urlsafe(24)
    expires = (datetime.now() + timedelta(days=current_app.config['INVITE_DAYS'])
               ).strftime('%Y-%m-%d %H:%M:%S')
    ex("""INSERT INTO company_memberships
          (company_id, user_id, role, status, invite_token, invite_expires_at)
          VALUES (?,?,?,?,?,?)""",
       (cid, uid, 'CEO', 'INVITED', token, expires))
    commit()
    return f'{BASE_URL}/activate/{token}'


def _user(email, name, password=DEMO_PASSWORD):
    u = q('SELECT id FROM users WHERE email=?', (email,), one=True)
    if u:
        return u['id']
    pw_hash = generate_password_hash(password) if password else None
    return ex('INSERT INTO users (email, full_name, password_hash) VALUES (?,?,?)',
              (email, name, pw_hash))


def seed_demo():
    if q("SELECT 1 FROM companies WHERE slug='athar-ops'", one=True):
        print('demo company already exists — run: py manage.py reset')
        return
    cid = ex("""INSERT INTO companies (name, slug, default_locale, setup_done)
                VALUES (?,?,?,1)""", ('الشركة التجريبية', 'athar-ops', 'ar'))

    def member(email, name, role, status='ACTIVE'):
        uid = _user(email, name)
        return ex("""INSERT INTO company_memberships
                     (company_id, user_id, role, status, joined_at)
                     VALUES (?,?,?,?,?)""", (cid, uid, role, status, now()))

    ceo = member('executive@ops.ng', 'منصور', 'CEO')
    sara = member('admin.design@ops.ng', 'سارة', 'DEPARTMENT_MANAGER')
    fahd = member('user.ops@design.ng', 'فهد', 'TEAM_MEMBER')
    reem = member('user2.ops@design.ng', 'ريم', 'TEAM_MEMBER')
    khaled = member('admin.finance@ops.ng', 'خالد', 'DEPARTMENT_MANAGER')
    lina = member('user.ops@finance.ng', 'لينا', 'TEAM_MEMBER')
    noura = member('admin.management@ops.ng', 'نورة', 'DEPARTMENT_MANAGER')
    # عمر: دعوة معلّقة (شاشة 04 و08)
    omar_uid = _user('user.ops@media.ng', 'عمر', None)
    omar_token = secrets.token_urlsafe(24)
    ex("""INSERT INTO company_memberships
          (company_id, user_id, role, status, invite_token, invite_expires_at)
          VALUES (?,?,?,?,?,?)""",
       (cid, omar_uid, 'TEAM_MEMBER', 'INVITED', omar_token,
        (datetime.now() + timedelta(days=7)).strftime('%Y-%m-%d %H:%M:%S')))

    def dept(name, desc, manager=None):
        return ex("""INSERT INTO departments (company_id, name, description,
                     manager_membership_id) VALUES (?,?,?,?)""",
                  (cid, name, desc, manager))

    design = dept('التصميم', 'الهوية والمطبوعات', sara)
    media = dept('الإعلام', 'المحتوى والنشر', None)  # «لم يعيَّن بعد» (شاشة 03)
    finance = dept('المالية', 'الميزانية والصرف', khaled)
    admin = dept('الإدارة', 'التشغيل الداخلي', noura)

    def join(d, m):
        ex("""INSERT INTO department_memberships (department_id, company_membership_id)
              VALUES (?,?)""", (d, m))

    for d, m in ((design, sara), (design, fahd), (design, reem),
                 (finance, khaled), (finance, lina), (admin, noura)):
        join(d, m)
    ex('UPDATE company_memberships SET invite_department_id=? WHERE id=(SELECT id FROM company_memberships WHERE user_id=? AND company_id=?)',
       (media, omar_uid, cid))

    winter = ex("""INSERT INTO projects (company_id, name, description, status,
                   start_date, due_date, created_by_membership_id)
                   VALUES (?,?,?,?,?,?,?)""",
                (cid, 'حملة الشتاء', 'تجميع مهام حملة الشتاء من قسمين في مكان واحد',
                 'ACTIVE', _d(-10), _d(50), ceo))
    q4 = ex("""INSERT INTO projects (company_id, name, description, status,
               start_date, due_date, created_by_membership_id) VALUES (?,?,?,?,?,?,?)""",
            (cid, 'تقرير الربع الرابع', '', 'ACTIVE', _d(-10), _d(35), ceo))
    rebrand = ex("""INSERT INTO projects (company_id, name, description, status,
                    start_date, due_date, created_by_membership_id) VALUES (?,?,?,?,?,?,?)""",
                 (cid, 'تجديد الهوية', '', 'ACTIVE', None, None, ceo))

    def task(dept_id, title, creator, status='NEW', priority='MEDIUM', assignee=None,
             project=None, start=None, due=None, desc='', completed=None):
        tid = ex("""INSERT INTO tasks (company_id, department_id, project_id,
                    created_by_membership_id, title, description, priority, status,
                    start_date, due_date, completed_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                 (cid, dept_id, project, creator, title, desc, priority, status,
                  start, due, completed))
        if assignee:
            ex("""INSERT INTO task_assignments (task_id, company_membership_id,
                  assigned_by_membership_id) VALUES (?,?,?)""", (tid, assignee, creator))
        ex("""INSERT INTO activity_logs (company_id, actor_membership_id, entity_type,
              entity_id, entity_label, action, detail) VALUES (?,?,?,?,?,?,?)""",
           (cid, creator, 'TASK', tid, title, 'TASK_CREATED', ''))
        return tid

    # ---- مهام قسم التصميم (مطابقة للشاشات 07 و10 و13 و14) ----
    task(design, 'تصميم هوية الحملة', sara, 'IN_PROGRESS', 'HIGH', sara,
         winter, _d(-8), _d(7))
    poster = task(design, 'بوستر الفعالية', ceo, 'IN_PROGRESS', 'MEDIUM', fahd,
                  winter, _d(-5), _d(6),
                  'تصميم بوستر الفعالية بمقاسين: نسخة للطباعة ونسخة للنشر الرقمي، مع الالتزام بألوان الحملة.')
    guide = task(design, 'دليل الاستخدام', sara, 'PENDING_APPROVAL', 'LOW', fahd,
                 None, _d(-12), _d(8))
    logo = task(design, 'تعديل الشعار', sara, 'BLOCKED', 'URGENT', sara,
                None, _d(-9), _d(-3))
    sponsors = task(design, 'تصميم عرض الرعاة', ceo, 'BLOCKED', 'MEDIUM', reem,
                    winter, _d(-7), _d(-3))
    task(design, 'تحديث صور الموقع', sara, 'NEW', 'MEDIUM', fahd, None, None, _d(12))
    booklet = task(design, 'كتيّب التعريف', sara, 'COMPLETED', 'MEDIUM', fahd,
                   None, _d(-20), _d(-14), completed=_d(-14))

    # دليل الاستخدام: تسليم أول أُعيد بسبب، ثم تسليم ثانٍ بانتظار الاعتماد (شاشة 21)
    ex("""INSERT INTO task_approvals (task_id, submitted_by_membership_id,
          reviewer_membership_id, decision, submission_note, review_note,
          submitted_at, decided_at) VALUES (?,?,?,?,?,?,?,?)""",
       (guide, fahd, sara, 'RETURNED', 'التسليم الأول', 'الصور بدقة منخفضة',
        _d(-6) + ' 10:00:00', _d(-4) + ' 09:00:00'))
    ex("""INSERT INTO task_approvals (task_id, submitted_by_membership_id,
          submission_note, submitted_at) VALUES (?,?,?,?)""",
       (guide, fahd, 'راجعت الفصل الثالث بالكامل', _d(-1) + ' 09:40:00'))
    ex("""INSERT INTO task_approvals (task_id, submitted_by_membership_id,
          reviewer_membership_id, decision, submitted_at, decided_at)
          VALUES (?,?,?,?,?,?)""",
       (booklet, fahd, sara, 'APPROVED', _d(-15) + ' 12:00:00', _d(-14) + ' 16:20:00'))

    # العوائق: مفتوح (تعديل الشعار) ومصعّد (تصميم عرض الرعاة) — شاشة 12
    ex("""INSERT INTO task_blockers (task_id, reported_by_membership_id, status,
          description, created_at) VALUES (?,?,?,?,?)""",
       (logo, sara, 'OPEN', 'بانتظار ملف المصدر من العميل', _d(-3) + ' 09:00:00'))
    ex("""INSERT INTO task_blockers (task_id, reported_by_membership_id, status,
          description, escalated_at, created_at) VALUES (?,?,?,?,?,?)""",
       (sponsors, fahd, 'ESCALATED', 'لم تُعتمد النصوص من إدارة الإعلام',
        _d(-1) + ' 11:00:00', _d(-2) + ' 11:00:00'))

    # ---- مهام بقية الأقسام ----
    task(media, 'كتابة نص الحملة', ceo, 'PENDING_APPROVAL', 'HIGH', None, winter,
         _d(-6), _d(4))
    task(media, 'جدولة النشر', ceo, 'NEW', 'MEDIUM', None, winter, None, _d(9))
    task(finance, 'إقفال مصروفات نوفمبر', khaled, 'IN_PROGRESS', 'HIGH', lina,
         q4, _d(-4), _d(5))
    task(finance, 'مراجعة عقود الموردين', khaled, 'COMPLETED', 'MEDIUM', lina,
         None, _d(-25), _d(-16), completed=_d(-16))
    task(admin, 'تحديث دليل السياسات', noura, 'IN_PROGRESS', 'LOW', noura,
         None, _d(-10), _d(14))
    task(design, 'شعار تجديد الهوية', ceo, 'NEW', 'HIGH', None, rebrand, None, _d(20))

    # إشعارات عيّنة (الأحداث الستة — شاشة 26)
    def notif(recipient, tag, body, actor, mins_ago):
        ex("""INSERT INTO notifications (company_id, recipient_membership_id,
              event_type, title, body, actor_name, entity_type, entity_id, created_at)
              VALUES (?,?,?,?,?,?,?,?,?)""",
           (cid, recipient, tag, body, body, actor, 'TASK', None, _ago(mins_ago)))

    notif(sara, 'TASK_NEW_FOR_DEPT', 'وصلت مهمة جديدة إلى قسم التصميم: بوستر الفعالية', 'منصور', 10)
    notif(fahd, 'TASK_ASSIGNED', 'أُسندت مهمة إلى فهد: دليل الاستخدام', 'سارة', 60)
    notif(sara, 'TASK_SUBMITTED', 'فهد أرسل مهمة للاعتماد: دليل الاستخدام', 'فهد', 180)
    notif(sara, 'BLOCKER_REPORTED', 'سُجّل عائق على مهمة: تعديل الشعار', 'سارة', 1440)
    notif(fahd, 'APPROVAL_APPROVED', 'اعتُمد تسليم مهمة: كتيّب التعريف', 'سارة', 1500)
    notif(fahd, 'APPROVAL_RETURNED', 'أُعيدت مهمة مع سبب: دليل الاستخدام', 'سارة', 5000)
    notif(reem, 'TASK_REASSIGNED', 'أُعيد توزيع مهمة: تصميم عرض الرعاة', 'سارة', 6000)

    # سجل نشاط عيّنة (الإجراءات السبعة — شاشة 27)
    def act(actor, entity_id, label, action, detail, mins_ago):
        ex("""INSERT INTO activity_logs (company_id, actor_membership_id, entity_type,
              entity_id, entity_label, action, detail, created_at)
              VALUES (?,?,?,?,?,?,?,?)""",
           (cid, actor, 'TASK', entity_id, label, action, detail, _ago(mins_ago)))

    act(fahd, guide, 'دليل الاستخدام', 'SUBMITTED', 'التسليم الأول', 200)
    act(sara, logo, 'تعديل الشعار', 'TASK_REASSIGNED', 'إلى ريم', 400)
    act(sara, booklet, 'كتيّب التعريف', 'APPROVED', 'بلا ملاحظات', 1600)
    act(sara, logo, 'تعديل الشعار', 'BLOCKER', 'بانتظار ملف المصدر', 1700)
    act(sara, guide, 'دليل الاستخدام', 'RETURNED', 'الصور بدقة منخفضة', 5200)
    act(fahd, sponsors, 'تصميم عرض الرعاة', 'BLOCKER_ESCALATED',
        'لم تُعتمد النصوص من إدارة الإعلام', 1450)

    commit()
    print('Demo seeded. Sign in at', BASE_URL)
    print('  CEO              executive@ops.ng        /', DEMO_PASSWORD)
    print('  Manager design   admin.design@ops.ng     /', DEMO_PASSWORD)
    print('  Manager finance  admin.finance@ops.ng    /', DEMO_PASSWORD)
    print('  Manager mgmt     admin.management@ops.ng /', DEMO_PASSWORD)
    print('  Member design    user.ops@design.ng, user2.ops@design.ng /', DEMO_PASSWORD)
    print('  Member finance   user.ops@finance.ng     /', DEMO_PASSWORD)
    print('  Pending invite (عمر):', f'{BASE_URL}/activate/{omar_token}')
