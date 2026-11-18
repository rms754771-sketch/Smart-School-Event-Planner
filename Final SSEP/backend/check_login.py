"""Read-only login diagnostic. Run from the backend folder:  python check_login.py

Prints WHY login would fail (missing secret, wrong database file, missing table, inactive account).
It never prints the secret or any password hash and never changes the database.
Optional: python check_login.py <username>   -> also asks for that user's password (hidden) and verifies it.
"""
import getpass
import sqlite3
import sys
from pathlib import Path

from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
load_dotenv(HERE / ".env")

import os  # noqa: E402
from auth_service import auth_secret_configured, verify_password  # noqa: E402
from database import DATABASE_URL  # noqa: E402


def main() -> int:
    problems = 0
    print("1) Signing secret (SSEP_AUTH_SECRET)")
    if auth_secret_configured():
        print("   OK - a secret of at least 32 characters is available.")
    else:
        problems += 1
        print("   PROBLEM - missing or shorter than 32 characters in backend/.env")

    print("2) Database file used by the server")
    print("   DATABASE_URL =", DATABASE_URL.split("@")[-1] if "@" in DATABASE_URL else DATABASE_URL)
    if not DATABASE_URL.startswith("sqlite:///"):
        print("   (not SQLite - skipping table check)")
        return problems
    db_file = Path(DATABASE_URL[len("sqlite:///"):])
    if not db_file.is_absolute():
        db_file = Path.cwd() / db_file
    if not db_file.exists():
        print("   PROBLEM - file not found:", db_file)
        return problems + 1
    print("   file:", db_file)
    con = sqlite3.connect(f"file:{db_file.as_posix()}?mode=ro", uri=True)
    try:
        tables = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
        if "admin_users" not in tables:
            print("   PROBLEM - table admin_users does not exist in this file (wrong database?)")
            return problems + 1
        print("3) Accounts (no hashes shown)")
        rows = con.execute("select username, role, is_active, account_status, password_hash from admin_users order by id").fetchall()
        for username, role, active, status, pw_hash in rows:
            ok = "OK " if (active and status == "approved") else "BLOCKED"
            fmt = "hash format OK" if str(pw_hash).startswith("pbkdf2_sha256$") else "UNKNOWN HASH FORMAT"
            print(f"   {ok:8} {username:24} role={role:6} active={bool(active)} status={status}  {fmt}")
        if len(sys.argv) > 1:
            wanted = sys.argv[1].strip().lower()
            row = next((r for r in rows if r[0] == wanted), None)
            if not row:
                print(f"4) No account named '{wanted}'.")
                return problems + 1
            typed = getpass.getpass(f"4) Password for {wanted} (typing is hidden): ")
            good = verify_password(typed, row[4])
            print("   Password check:", "CORRECT" if good else "WRONG (this would give 'Incorrect username or password')")
            problems += 0 if good else 1
    finally:
        con.close()
    print("\nResult:", "everything the server needs for login is in place." if not problems else f"{problems} problem(s) found - see above.")
    return problems


if __name__ == "__main__":
    raise SystemExit(1 if main() else 0)
