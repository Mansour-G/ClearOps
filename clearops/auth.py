# -*- coding: utf-8 -*-
"""ClearOps — authentication: login, activation by invite, company choice.

FR-AUTH-01..05. No self-registration (FR-AUTH-03): the first CEO account is
created by the platform owner (seed.py CLI stands in for the undesigned
platform-owner screen, FR-AUTH-06 open point); everyone else is invited from
inside the company. Activation links are valid for INVITE_DAYS days and are
handed over manually (no outbound email in this release).
"""
from functools import wraps
from flask import (Blueprint, render_template, request, redirect, url_for,
                   session, g, flash, current_app)
from werkzeug.security import generate_password_hash, check_password_hash
from .db import q, ex, commit, now
from .i18n import translate
from . import core

bp = Blueprint('auth', __name__)


def t(key, **kw):
    return translate(g.get('locale', 'ar'), key, **kw)


def login_required(role=None):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            if not g.get('membership'):
                return redirect(url_for('auth.login'))
            if role and g.membership['role'] != role:
                flash(t('not_allowed'))
                return redirect(url_for('index'))
            return fn(*a, **kw)
        return wrapper
    return deco


@bp.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'GET' and g.get('membership'):
        return redirect(url_for('index'))
    if request.method == 'POST':
        email = (request.form.get('email') or '').strip().lower()
        password = request.form.get('password') or ''
        user = q('SELECT * FROM users WHERE lower(email)=?', (email,), one=True)
        if not user or not user['password_hash'] or not check_password_hash(user['password_hash'], password):
            flash(t('bad_credentials'))
            return render_template('login.html')
        mships = q("""SELECT cm.*, c.name AS company_name FROM company_memberships cm
                      JOIN companies c ON c.id = cm.company_id
                      WHERE cm.user_id=? AND cm.status='ACTIVE'""", (user['id'],))
        if not mships:
            flash(t('account_not_active'))
            return render_template('login.html')
        session.clear()
        session['user_id'] = user['id']
        if len(mships) == 1:
            _enter(mships[0])
            return redirect(url_for('index'))
        return redirect(url_for('auth.choose_company'))
    return render_template('login.html')


def _enter(membership):
    session['membership_id'] = membership['id']
    comp = q('SELECT * FROM companies WHERE id=?', (membership['company_id'],), one=True)
    session['locale'] = comp['default_locale'] if comp else 'ar'


@bp.route('/choose-company', methods=['GET', 'POST'])
def choose_company():
    uid = session.get('user_id')
    if not uid:
        return redirect(url_for('auth.login'))
    mships = q("""SELECT cm.*, c.name AS company_name FROM company_memberships cm
                  JOIN companies c ON c.id = cm.company_id
                  WHERE cm.user_id=? AND cm.status='ACTIVE'""", (uid,))
    if request.method == 'POST':
        mid = request.form.get('membership_id', type=int)
        chosen = next((m for m in mships if m['id'] == mid), None)
        if chosen:
            _enter(chosen)
            return redirect(url_for('index'))
    return render_template('choose_company.html', memberships=mships)


@bp.route('/activate/<token>', methods=['GET', 'POST'])
def activate(token):
    m = q("""SELECT cm.*, u.email, u.full_name, c.default_locale, c.name AS company_name
             FROM company_memberships cm
             JOIN users u ON u.id = cm.user_id
             JOIN companies c ON c.id = cm.company_id
             WHERE cm.invite_token=? AND cm.status='INVITED'""", (token,), one=True)
    if not m or (m['invite_expires_at'] and m['invite_expires_at'] < now()):
        flash(t('invite_invalid'))
        return render_template('login.html')
    g.locale = m['default_locale']
    role_label = t('role_' + m['role'])
    if request.method == 'POST':
        p1 = request.form.get('password') or ''
        p2 = request.form.get('password2') or ''
        if len(p1) < 8:
            flash(t('password_short'))
        elif p1 != p2:
            flash(t('password_mismatch'))
        else:
            ex('UPDATE users SET password_hash=? WHERE id=?',
               (generate_password_hash(p1), m['user_id']))
            ex("""UPDATE company_memberships
                  SET status='ACTIVE', invite_token=NULL, joined_at=? WHERE id=?""",
               (now(), m['id']))
            # FR-SET-04: on acceptance the membership is activated and linked
            # to its department.
            if m['invite_department_id']:
                ex("""INSERT INTO department_memberships
                      (department_id, company_membership_id) VALUES (?,?)
                      ON CONFLICT DO NOTHING""",
                   (m['invite_department_id'], m['id']))
            commit()
            session.clear()
            session['user_id'] = m['user_id']
            session['membership_id'] = m['id']
            session['locale'] = m['default_locale']
            return redirect(url_for('index'))
    return render_template('activate.html', invite=m, role_label=role_label)


@bp.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('auth.login'))


@bp.route('/lang/<code>')
def set_lang(code):
    if code in ('ar', 'en'):
        session['locale'] = code
    return redirect(request.referrer or url_for('index'))
