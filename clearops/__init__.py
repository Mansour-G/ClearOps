# -*- coding: utf-8 -*-
"""ClearOps — application factory."""
import os
from flask import Flask, g, session, redirect, url_for, request, render_template

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


DEV_SECRET = 'clearops-dev-secret-change-me'


def create_app(test_config=None):
    # Static files live in public/static: Vercel serves public/** from its CDN,
    # and Flask serves the same folder at /static locally.
    app = Flask(__name__, static_folder=os.path.join(BASE_DIR, 'public', 'static'),
                static_url_path='/static')
    on_vercel = bool(os.environ.get('VERCEL'))
    # FR-ATT-06: the attachment size limit is configurable (default 25MB). On
    # Vercel a request body cannot exceed 4.5MB, so the default there is 4MB.
    upload_mb = float(os.environ.get('CLEAROPS_MAX_UPLOAD_MB', 4 if on_vercel else 25))
    app.config.update(
        SECRET_KEY=os.environ.get('CLEAROPS_SECRET', DEV_SECRET),
        SESSION_COOKIE_SAMESITE='Lax',
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=on_vercel,
        DATABASE=os.path.join(BASE_DIR, 'clearops.db'),
        DATABASE_URL=os.environ.get('DATABASE_URL') or os.environ.get('POSTGRES_URL'),
        UPLOAD_DIR=os.path.join(BASE_DIR, 'uploads'),
        BLOB_STORAGE=bool(os.environ.get('BLOB_READ_WRITE_TOKEN')
                          or os.environ.get('BLOB_STORE_ID')),
        MAX_CONTENT_LENGTH=int(upload_mb * 1024 * 1024),
        ALLOWED_EXTENSIONS={'png', 'jpg', 'jpeg', 'gif', 'webp', 'svg',
                            'pdf', 'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx',
                            'txt', 'csv', 'zip', 'mp4', 'mov', 'webm', 'mp3', 'wav'},
        INVITE_DAYS=7,
    )
    if test_config:
        app.config.update(test_config)
    if on_vercel:
        missing = [name for name, ok in (
            ('CLEAROPS_SECRET', app.config['SECRET_KEY'] != DEV_SECRET),
            ('DATABASE_URL (Neon Postgres)', app.config['DATABASE_URL']),
            ('BLOB_READ_WRITE_TOKEN or BLOB_STORE_ID (Vercel Blob)', app.config['BLOB_STORAGE']),
        ) if not ok]
        if missing:
            raise RuntimeError('ClearOps on Vercel needs: ' + ', '.join(missing))
    if not app.config['BLOB_STORAGE']:
        os.makedirs(app.config['UPLOAD_DIR'], exist_ok=True)

    from . import db
    with app.app_context():
        db.init_app(app)

    from .db import q
    from .i18n import translate
    from . import core, assistant

    @app.before_request
    def load_identity():
        g.user = None
        g.membership = None
        g.company = None
        g.locale = session.get('locale', 'ar')
        uid = session.get('user_id')
        mid = session.get('membership_id')
        if uid:
            g.user = q('SELECT * FROM users WHERE id=?', (uid,), one=True)
        if g.user and mid:
            m = q("""SELECT cm.* FROM company_memberships cm
                     WHERE cm.id=? AND cm.user_id=? AND cm.status='ACTIVE'""",
                  (mid, uid), one=True)
            if m:
                g.membership = m
                g.company = q('SELECT * FROM companies WHERE id=?', (m['company_id'],), one=True)
                g.locale = session.get('locale') or g.company['default_locale']

    @app.after_request
    def turbo_form_status(response):
        # Turbo only renders a form response that redirects or carries an
        # error status. A POST that re-renders its page (failed login, a form
        # with missing fields) therefore answers 422 for Turbo requests.
        if (request.method == 'POST' and response.status_code == 200
                and response.mimetype == 'text/html'
                and 'text/vnd.turbo-stream.html' in request.headers.get('Accept', '')):
            response.status_code = 422
        return response

    @app.context_processor
    def inject_helpers():
        def t(key, **kw):
            return translate(g.get('locale', 'ar'), key, **kw)

        def tdir():
            return 'rtl' if g.get('locale', 'ar') == 'ar' else 'ltr'

        unread = 0
        home = 'auth.login'
        dept = None
        my_depts = []
        if g.get('membership'):
            unread = core.unread_count(g.membership['id'])
            role = g.membership['role']
            if role == core.ROLE_CEO:
                home = 'ceo.dashboard'
            elif role == core.ROLE_MGR:
                home = 'mgr.dashboard'
                my_depts = core.depts_of_manager(g.membership)
                dept = core.dept_of_manager(g.membership)
            else:
                home = 'member.dashboard'
                dept = core.member_department(g.membership['id'])
        from .db import today
        return dict(t=t, tdir=tdir, me=g.get('user'), membership=g.get('membership'),
                    company=g.get('company'), unread_count=unread, home_endpoint=home,
                    my_dept=dept, my_depts=my_depts, overdue_days=core.overdue_days,
                    is_overdue=core.is_overdue, today_str=today(),
                    assistant_enabled=assistant.enabled())

    from . import auth, views_ceo, views_mgr, views_member, views_tasks, views_assistant
    app.register_blueprint(views_assistant.bp)
    app.register_blueprint(auth.bp)
    app.register_blueprint(views_ceo.bp)
    app.register_blueprint(views_mgr.bp)
    app.register_blueprint(views_member.bp)
    app.register_blueprint(views_tasks.bp)

    @app.route('/')
    def index():
        if not g.get('membership'):
            if g.get('user'):
                return redirect(url_for('auth.login'))
            return render_template('landing.html')
        role = g.membership['role']
        if role == core.ROLE_CEO:
            if g.company and not g.company['setup_done']:
                return redirect(url_for('ceo.setup_step1'))
            return redirect(url_for('ceo.dashboard'))
        if role == core.ROLE_MGR:
            return redirect(url_for('mgr.dashboard'))
        return redirect(url_for('member.dashboard'))

    return app
