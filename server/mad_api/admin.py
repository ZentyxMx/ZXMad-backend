"""Administration CLI. Tokens are printed once and stored only as hashes; they expire after
`MAD_TOKEN_TTL_DAYS` days (0 = never).

python -m mad_api.admin create-department "Ventas"
python -m mad_api.admin create-employee <department-id> "Ana Pérez" --email ana@empresa.com [--admin]
python -m mad_api.admin list-departments
python -m mad_api.admin list-employees [<department-id>]
python -m mad_api.admin rotate-token <employee-id>     # new token; the old one stops working
python -m mad_api.admin revoke <employee-id>           # the token stops working
python -m mad_api.admin activate <employee-id>
python -m mad_api.admin set-role <employee-id> admin|member
python -m mad_api.admin verify-audit <goal-id | kb-<department-id>>
python -m mad_api.admin create-mcp-token <employee-id> "Claude Code" --scopes mad:read mad:execute [--days 30]
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime

from . import audit
from .config import get_settings
from .store import Store


def _when(ms: int | None) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d") if ms else "never"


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
    sub.add_parser("list-departments")
    le = sub.add_parser("list-employees")
    le.add_argument("department_id", nargs="?", default=None)
    for name in ("rotate-token", "revoke", "activate"):
        sub.add_parser(name).add_argument("employee_id")
    r = sub.add_parser("set-role")
    r.add_argument("employee_id")
    r.add_argument("role", choices=["member", "admin"])
    va = sub.add_parser("verify-audit")
    va.add_argument("scope")
    mt = sub.add_parser("create-mcp-token")
    mt.add_argument("employee_id")
    mt.add_argument("name")
    mt.add_argument("--scopes", nargs="+", required=True)
    mt.add_argument("--days", type=int, default=30)
    args = parser.parse_args(argv)

    settings = get_settings()
    store = Store(settings.database_url)
    store.migrate()
    ttl = settings.token_ttl_days
    if args.cmd == "create-department":
        dept = store.create_department(args.name)
        print(f"department: {dept.id}")
    elif args.cmd == "create-employee":
        emp, token = store.create_employee(
            args.department_id, args.name, args.email, "admin" if args.admin else "member", ttl
        )
        print(f"employee: {emp.id}")
        print(f"token (shown once, expires {_when(emp.expires_at)}; paste it in MADI > MAD): {token}")
    elif args.cmd == "list-departments":
        for dept in store.departments():
            print(f"{dept.id}  {dept.name}")
    elif args.cmd == "list-employees":
        for emp in store.employees(args.department_id):
            state = "active" if emp.active else "revoked"
            print(
                f"{emp.id}  {emp.department_id}  {emp.role:6}  {state:7}  expires {_when(emp.expires_at)}"
                f"  last used {_when(emp.last_used_at)}  {emp.name}"
            )
    elif args.cmd == "rotate-token":
        token = store.rotate_token(args.employee_id, ttl)
        if token is None:
            print("unknown employee", file=sys.stderr)
            return 1
        print(f"new token (shown once; the previous one no longer works): {token}")
    elif args.cmd in ("revoke", "activate"):
        if not store.set_active(args.employee_id, args.cmd == "activate"):
            print("unknown employee", file=sys.stderr)
            return 1
        print("token revoked" if args.cmd == "revoke" else "employee active")
    elif args.cmd == "set-role":
        if not store.set_role(args.employee_id, args.role):
            print("unknown employee", file=sys.stderr)
            return 1
        print(f"role: {args.role}")
    elif args.cmd == "create-mcp-token":
        from .mcp_server import ALL_SCOPES

        unknown = sorted(set(args.scopes) - set(ALL_SCOPES))
        if unknown:
            print(f"unknown scopes: {', '.join(unknown)} (available: {', '.join(ALL_SCOPES)})", file=sys.stderr)
            return 1
        row, token = store.create_api_token(args.employee_id, args.name, args.scopes, args.days)
        print(f"mcp token {row.id} {row.scopes}, expires {_when(row.expires_at)} (shown once): {token}")
    elif args.cmd == "verify-audit":
        result = audit.verify(store.audit_of(args.scope))
        print(result)
        return 0 if result["ok"] else 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
