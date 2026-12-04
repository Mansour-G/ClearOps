# -*- coding: utf-8 -*-
"""ClearOps — database layer.

SQLite locally; Postgres when DATABASE_URL is configured (serverless hosting,
where the local filesystem does not persist). Queries are written once with
`?` placeholders and translated for Postgres.

Schema follows the PRD ERD (section 9): 13 logical entities, plus the fields
the PRD itself flags as missing and proposes (FR-DAT-06/07/08):
soft delete fields on TASKS, CEO decision fields on TASK_BLOCKERS,
submission_note on TASK_APPROVALS.
"""
import sqlite3
from contextlib import contextmanager
from datetime import datetime, date, timedelta
from flask import g, current_app

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS companies (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  slug TEXT NOT NULL UNIQUE,
  default_locale TEXT NOT NULL DEFAULT 'ar',
  setup_done INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  email TEXT NOT NULL UNIQUE,
  full_name TEXT NOT NULL,
  password_hash TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS company_memberships (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  company_id INTEGER NOT NULL REFERENCES companies(id),
  user_id INTEGER NOT NULL REFERENCES users(id),
  role TEXT NOT NULL CHECK (role IN ('CEO','DEPARTMENT_MANAGER','TEAM_MEMBER')),
  status TEXT NOT NULL DEFAULT 'INVITED' CHECK (status IN ('INVITED','ACTIVE','SUSPENDED')),
  invite_token TEXT UNIQUE,
  invite_expires_at TEXT,
  invite_department_id INTEGER REFERENCES departments(id),
  joined_at TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE (company_id, user_id)
);

CREATE TABLE IF NOT EXISTS departments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  company_id INTEGER NOT NULL REFERENCES companies(id),
  name TEXT NOT NULL,
  description TEXT DEFAULT '',
  manager_membership_id INTEGER REFERENCES company_memberships(id),
  is_active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS department_memberships (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  department_id INTEGER NOT NULL REFERENCES departments(id),
  company_membership_id INTEGER NOT NULL REFERENCES company_memberships(id),
  status TEXT NOT NULL DEFAULT 'ACTIVE',
  joined_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE (department_id, company_membership_id)
);

CREATE TABLE IF NOT EXISTS projects (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  company_id INTEGER NOT NULL REFERENCES companies(id),
  name TEXT NOT NULL,
  description TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE','COMPLETED','ARCHIVED')),
  start_date TEXT,
  due_date TEXT,
  created_by_membership_id INTEGER REFERENCES company_memberships(id),
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  company_id INTEGER NOT NULL REFERENCES companies(id),
  department_id INTEGER NOT NULL REFERENCES departments(id),
  project_id INTEGER REFERENCES projects(id),
  created_by_membership_id INTEGER NOT NULL REFERENCES company_memberships(id),
  title TEXT NOT NULL,
  description TEXT DEFAULT '',
  priority TEXT NOT NULL DEFAULT 'MEDIUM' CHECK (priority IN ('LOW','MEDIUM','HIGH','URGENT')),
  status TEXT NOT NULL DEFAULT 'NEW' CHECK (status IN ('NEW','IN_PROGRESS','BLOCKED','PENDING_APPROVAL','COMPLETED')),
  start_date TEXT,
  due_date TEXT,
  submitted_at TEXT,
  completed_at TEXT,
  deleted_at TEXT,
  deleted_by_membership_id INTEGER REFERENCES company_memberships(id),
  delete_reason TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS task_assignments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER NOT NULL REFERENCES tasks(id),
  company_membership_id INTEGER NOT NULL REFERENCES company_memberships(id),
  assigned_by_membership_id INTEGER NOT NULL REFERENCES company_memberships(id),
  assigned_at TEXT NOT NULL DEFAULT (datetime('now')),
  unassigned_at TEXT,
  assignment_note TEXT
);

CREATE TABLE IF NOT EXISTS task_attachments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER NOT NULL REFERENCES tasks(id),
  uploaded_by_membership_id INTEGER NOT NULL REFERENCES company_memberships(id),
  storage_key TEXT NOT NULL,
  original_filename TEXT NOT NULL,
  mime_type TEXT,
  size_bytes INTEGER NOT NULL DEFAULT 0,
  uploaded_at TEXT NOT NULL DEFAULT (datetime('now')),
  deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS task_blockers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER NOT NULL REFERENCES tasks(id),
  reported_by_membership_id INTEGER NOT NULL REFERENCES company_memberships(id),
  resolved_by_membership_id INTEGER REFERENCES company_memberships(id),
  status TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN','ESCALATED','RESOLVED')),
  description TEXT NOT NULL,
  resolution_note TEXT,
  ceo_decision_note TEXT,
  ceo_decided_by_membership_id INTEGER REFERENCES company_memberships(id),
  ceo_decided_at TEXT,
  escalated_at TEXT,
  resolved_at TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS task_approvals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER NOT NULL REFERENCES tasks(id),
  submitted_by_membership_id INTEGER NOT NULL REFERENCES company_memberships(id),
  reviewer_membership_id INTEGER REFERENCES company_memberships(id),
  decision TEXT CHECK (decision IN ('APPROVED','RETURNED')),
  submission_note TEXT,
  review_note TEXT,
  submitted_at TEXT NOT NULL DEFAULT (datetime('now')),
  decided_at TEXT
);

CREATE TABLE IF NOT EXISTS notifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  company_id INTEGER NOT NULL REFERENCES companies(id),
  recipient_membership_id INTEGER NOT NULL REFERENCES company_memberships(id),
  event_type TEXT NOT NULL,
  title TEXT NOT NULL,
  body TEXT DEFAULT '',
  actor_name TEXT DEFAULT '',
  entity_type TEXT,
  entity_id INTEGER,
  read_at TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS activity_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  company_id INTEGER NOT NULL REFERENCES companies(id),
  actor_membership_id INTEGER NOT NULL REFERENCES company_memberships(id),
  entity_type TEXT NOT NULL,
  entity_id INTEGER NOT NULL,
  entity_label TEXT DEFAULT '',
  action TEXT NOT NULL,
  detail TEXT DEFAULT '',
  before_data TEXT,
  after_data TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- In-app assistant: a daily question counter per user. Questions and answers
-- are deliberately not stored.
CREATE TABLE IF NOT EXISTS assistant_usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  membership_id INTEGER NOT NULL REFERENCES company_memberships(id),
  day TEXT NOT NULL,
  uses INTEGER NOT NULL DEFAULT 0,
  UNIQUE (membership_id, day)
);

CREATE INDEX IF NOT EXISTS idx_tasks_company_dept ON tasks(company_id, department_id);
CREATE INDEX IF NOT EXISTS idx_assign_task ON task_assignments(task_id);
CREATE INDEX IF NOT EXISTS idx_notif_recipient ON notifications(recipient_membership_id, read_at);
CREATE INDEX IF NOT EXISTS idx_log_company ON activity_logs(company_id, created_at);
"""


TABLES = ['assistant_usage', 'activity_logs', 'notifications', 'task_approvals', 'task_blockers',
          'task_attachments', 'task_assignments', 'tasks', 'projects',
          'department_memberships', 'departments', 'company_memberships',
          'users', 'companies']


def _pg_schema():
    s = SCHEMA.replace('PRAGMA foreign_keys = ON;', '')
    s = s.replace('INTEGER PRIMARY KEY AUTOINCREMENT', 'SERIAL PRIMARY KEY')
    s = s.replace("(datetime('now'))",
                  "(to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS'))")
    # company_memberships and departments reference each other; Postgres needs
    # the referenced table to exist, so this foreign key is added afterwards.
    s = s.replace('invite_department_id INTEGER REFERENCES departments(id)',
                  'invite_department_id INTEGER')
    return s + """
DO $$ BEGIN
  ALTER TABLE company_memberships ADD CONSTRAINT fk_invite_department
    FOREIGN KEY (invite_department_id) REFERENCES departments(id);
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;
"""


class PgRow:
    """Mimics sqlite3.Row: access by column name or index, dict(row) works."""
    __slots__ = ('_names', '_index', '_values')

    def __init__(self, names, index, values):
        self._names, self._index, self._values = names, index, values

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        try:
            return self._values[self._index[key]]
        except KeyError:
            raise IndexError(f'No item with that key: {key}') from None

    def keys(self):
        return list(self._names)

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)


def _pg_row_factory(cursor):
    names = [c.name for c in (cursor.description or [])]
    index = {n: i for i, n in enumerate(names)}
    return lambda values: PgRow(names, index, values)


def is_pg(app=None):
    return bool((app or current_app).config.get('DATABASE_URL'))


def _pg_connect(url):
    import psycopg
    # prepare_threshold=None: pooled (PgBouncer) connections can't keep
    # server-side prepared statements between transactions.
    return psycopg.connect(url, row_factory=_pg_row_factory, prepare_threshold=None)


def _pg_sql(sql, args):
    if not args:
        return sql
    return sql.replace('%', '%%').replace('?', '%s')


def get_db():
    if 'db' not in g:
        if is_pg():
            g.db = _pg_connect(current_app.config['DATABASE_URL'])
        else:
            g.db = sqlite3.connect(current_app.config['DATABASE'])
            g.db.row_factory = sqlite3.Row
            g.db.execute('PRAGMA foreign_keys = ON')
    return g.db


def close_db(e=None):
    db = g.pop('db', None)
    if db is not None:
        db.close()


def init_db(app):
    if is_pg(app):
        with _pg_connect(app.config['DATABASE_URL']) as conn:
            conn.execute(_pg_schema())
        return
    conn = sqlite3.connect(app.config['DATABASE'])
    conn.executescript(SCHEMA)
    conn.commit()
    conn.close()


def drop_all(app):
    """Dev reset: remove every ClearOps table (Postgres) or the SQLite file."""
    import os
    if is_pg(app):
        with _pg_connect(app.config['DATABASE_URL']) as conn:
            conn.execute('DROP TABLE IF EXISTS ' + ', '.join(TABLES) + ' CASCADE')
        return 'all ClearOps tables dropped (Postgres)'
    dbp = app.config['DATABASE']
    if os.path.exists(dbp):
        os.remove(dbp)
    return 'database removed: ' + dbp


def q(sql, args=(), one=False):
    db = get_db()
    if is_pg():
        cur = db.execute(_pg_sql(sql, args), tuple(args) or None)
    else:
        cur = db.execute(sql, args)
    rows = cur.fetchall()
    return (rows[0] if rows else None) if one else rows


def ex(sql, args=()):
    """Execute a write; for INSERT returns the new row id."""
    db = get_db()
    if not is_pg():
        return db.execute(sql, args).lastrowid
    insert = sql.lstrip()[:6].upper() == 'INSERT'
    if insert:
        sql = sql.rstrip().rstrip(';') + ' RETURNING id'
    cur = db.execute(_pg_sql(sql, args), tuple(args) or None)
    if insert:
        row = cur.fetchone()
        return row[0] if row else None
    return None


@contextmanager
def savepoint():
    """Isolate a statement whose failure must not abort the surrounding work.
    Postgres aborts the whole transaction on any error, so it needs a
    savepoint; SQLite does not."""
    if not is_pg():
        yield
        return
    db = get_db()
    db.execute('SAVEPOINT sp_isolated')
    try:
        yield
    except Exception:
        db.execute('ROLLBACK TO SAVEPOINT sp_isolated')
        raise
    db.execute('RELEASE SAVEPOINT sp_isolated')


def commit():
    get_db().commit()


def today():
    return date.today().isoformat()


def now():
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def days_ago(n):
    return (datetime.now() - timedelta(days=n)).strftime('%Y-%m-%d %H:%M:%S')


def month_start():
    return date.today().replace(day=1).isoformat()


def quarter_start():
    d = date.today()
    return d.replace(month=(d.month - 1) // 3 * 3 + 1, day=1).isoformat()


def init_app(app):
    app.teardown_appcontext(close_db)
    init_db(app)
