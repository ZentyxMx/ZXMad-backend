"""Administration CLI. Tokens are printed once and stored only as hashes.

python -m mad_api.admin create-department "Ventas"
python -m mad_api.admin create-employee <department-id> "Ana Pérez" --email ana@empresa.com [--admin]
"""

from __future__ import annotations

import argparse
import sys

from .config import get_settings
from .store import Store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mad-admin")
    sub = parser.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("create-department")
    d.add_argument("name")
    e = sub.add_parser("create-employee")
    e.add_argument("department_id")
    e.add_argument("name")
    e.add_argument("--email", default="")
    e.add_argument("--admin", action="store_true")
    args = parser.parse_args(argv)

    store = Store(get_settings().database_url)
    store.create_all()
    if args.cmd == "create-department":
        dept = store.create_department(args.name)
        print(f"department: {dept.id}")
    else:
        emp, token = store.create_employee(
            args.department_id, args.name, args.email, "admin" if args.admin else "member"
        )
        print(f"employee: {emp.id}")
        print(f"token (shown once, give it to the employee for MADI › Settings › MAD server): {token}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
