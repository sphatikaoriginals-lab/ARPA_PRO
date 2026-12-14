"""Create a prescriber or admin account.

    .venv/bin/python scripts/create_user.py --email dr@clinic.in --name "Dr Name" --role admin

The password is asked for on the terminal, never passed as an argument (shell
history is not a place for credentials).
"""
import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from auth import create_user  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--email", required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--role", default="prescriber", choices=["prescriber", "admin"])
    ap.add_argument("--clinic", default=None)
    args = ap.parse_args()

    pw = getpass.getpass("Password (min 12 chars): ")
    if len(pw) < 12:
        print("Too short. Use at least 12 characters.", file=sys.stderr)
        return 1
    if pw != getpass.getpass("Repeat password: "):
        print("Passwords do not match.", file=sys.stderr)
        return 1

    user_id = create_user(args.email, args.name, pw, args.role, args.clinic)
    print(f"Created {args.role} {args.email} (user_id={user_id})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
