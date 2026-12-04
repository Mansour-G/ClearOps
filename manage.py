# -*- coding: utf-8 -*-
"""ClearOps — platform-owner CLI (stands in for the undesigned platform-owner
flow, PRD FR-AUTH-06 open point).

Usage:
  py manage.py create-company "اسم الشركة" slug ceo@email "اسم المدير التنفيذي"
      → creates the company + first CEO invitation and prints the activation link.
  py manage.py seed-demo
      → creates a full demo company with the sample data of the approved screens.
  py manage.py reset
      → deletes all ClearOps data: the SQLite file, or every ClearOps table
        when DATABASE_URL points at Postgres (asks nothing — dev only).

Production (Vercel): add  --env .env.local  before the command to load the
variables pulled with `vercel env pull .env.local`; the command then runs
against that Postgres database instead of the local SQLite file:
  py manage.py --env .env.local seed-demo
"""
import os
import sys


def load_env_file(path):
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            os.environ[key.strip()] = value.strip().strip('"').strip("'")


args = sys.argv[1:]
if len(args) >= 2 and args[0] == '--env':
    load_env_file(args[1])
    args = args[2:]

from clearops import create_app  # noqa: E402  (after the env file is loaded)

app = create_app()


def main():
    if not args:
        print(__doc__)
        return
    cmd = args[0]
    with app.app_context():
        from clearops import seed
        if cmd == 'create-company' and len(args) >= 5:
            url = seed.create_company(args[1], args[2], args[3], args[4])
            print('Activation link:', url)
        elif cmd == 'seed-demo':
            seed.seed_demo()
        elif cmd == 'reset':
            from clearops.db import drop_all
            print(drop_all(app))
        else:
            print(__doc__)


if __name__ == '__main__':
    main()
