# -*- coding: utf-8 -*-
"""Copy every ClearOps table from one Postgres database to another.

Used once to move the live data from the Virginia database to the London one.
Reads both URLs from an env file (default .env.local):
  python scripts/copy_db.py SOURCE_VAR TARGET_VAR [--env .env.local]

The target must be empty (no ClearOps tables yet); the script creates the
schema there, copies rows in dependency order, then resets the id sequences.
Nothing is changed in the source database.
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import psycopg
from clearops.db import TABLES, _pg_schema


def load_env(path):
    vals = {}
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            k, v = line.split('=', 1)
            vals[k.strip()] = v.strip().strip('"')
    return vals


def main():
    args = [a for a in sys.argv[1:]]
    env_file = '.env.local'
    if '--env' in args:
        i = args.index('--env')
        env_file = args[i + 1]
        del args[i:i + 2]
    src_var, dst_var = args
    env = load_env(env_file)
    src_url, dst_url = env[src_var], env[dst_var]
    if src_url == dst_url:
        sys.exit('source and target are the same database')

    order = list(reversed(TABLES))  # parents first
    with psycopg.connect(src_url, prepare_threshold=None) as src, \
            psycopg.connect(dst_url, prepare_threshold=None) as dst:
        existing = dst.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema='public' AND table_name = ANY(%s)", (TABLES,)).fetchone()[0]
        if existing:
            sys.exit(f'target already has {existing} ClearOps tables; refusing to copy')
        dst.execute(_pg_schema())

        invite_depts = []
        for table in order:
            cur = src.execute(f'SELECT * FROM {table} ORDER BY id')
            cols = [c.name for c in cur.description]
            rows = cur.fetchall()
            if table == 'company_memberships':
                # departments are not copied yet (circular reference), so
                # invite_department_id is filled in afterwards.
                k = cols.index('invite_department_id')
                invite_depts = [(r[k], r[0]) for r in rows if r[k] is not None]
                rows = [tuple(None if i == k else v for i, v in enumerate(r)) for r in rows]
            if rows:
                ph = ', '.join(['%s'] * len(cols))
                with dst.cursor() as c:
                    c.executemany(f'INSERT INTO {table} ({", ".join(cols)}) VALUES ({ph})', rows)
            dst.execute(
                f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), "
                f"COALESCE((SELECT max(id) FROM {table}), 0) + 1, false)")
            print(f'{table}: {len(rows)} rows')
        with dst.cursor() as c:
            c.executemany('UPDATE company_memberships SET invite_department_id=%s WHERE id=%s',
                          invite_depts)
        dst.commit()

        # verify counts
        bad = []
        for table in order:
            a = src.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
            b = dst.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
            if a != b:
                bad.append(f'{table}: source {a}, target {b}')
        print('verify:', 'all row counts match' if not bad else '; '.join(bad))


if __name__ == '__main__':
    main()
