# -*- coding: utf-8 -*-
"""ClearOps — in-app assistant page and question endpoint (all roles)."""
from flask import Blueprint, render_template, request, jsonify, g, redirect, url_for
from .auth import login_required
from . import assistant
from .core import t

bp = Blueprint('assistant', __name__, url_prefix='/assistant')

ERRORS = {'empty': 'assistant_err_empty', 'limit': 'assistant_err_limit',
          'busy': 'assistant_err_busy', 'refused': 'assistant_err_refused',
          'unavailable': 'assistant_err_unavailable'}


@bp.route('/')
@login_required()
def page():
    if not assistant.enabled():
        return redirect(url_for('index'))
    left = max(0, assistant.daily_limit() - assistant.used_today(g.membership['id']))
    return render_template('assistant.html', left=left)


@bp.route('/ask', methods=['POST'])
@login_required()
def ask():
    if not assistant.enabled():
        return jsonify(ok=False, error=t('assistant_err_unavailable')), 404
    data = request.get_json(silent=True) or {}
    ok, text = assistant.ask(g.membership, data.get('question'), data.get('history'))
    if ok:
        left = max(0, assistant.daily_limit() - assistant.used_today(g.membership['id']))
        return jsonify(ok=True, answer=text, left=left)
    return jsonify(ok=False, error=t(ERRORS.get(text, 'assistant_err_unavailable'))), \
        (429 if text == 'limit' else 400 if text == 'empty' else 200)
