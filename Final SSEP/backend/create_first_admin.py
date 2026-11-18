"""Create the first administrator. Set SSEP_BOOTSTRAP_ADMIN_* in backend/.env."""
import os
from pathlib import Path
from dotenv import load_dotenv
load_dotenv(Path(__file__).with_name(".env"))
from database import SessionLocal
from models import AdminUser
from auth_service import hash_password

def main():
    username = os.getenv("SSEP_BOOTSTRAP_ADMIN_USERNAME", "").strip()
    password = os.getenv("SSEP_BOOTSTRAP_ADMIN_PASSWORD", "")
    full_name = os.getenv("SSEP_BOOTSTRAP_ADMIN_FULL_NAME", "").strip()
    if not username or not password or not full_name:
        raise SystemExit("Set SSEP_BOOTSTRAP_ADMIN_USERNAME, SSEP_BOOTSTRAP_ADMIN_PASSWORD and SSEP_BOOTSTRAP_ADMIN_FULL_NAME in backend/.env.")
    db = SessionLocal()
    try:
        if db.query(AdminUser).filter(AdminUser.role == "admin").count():
            raise SystemExit("An administrator already exists. First-admin bootstrap is disabled.")
        user = AdminUser(full_name=full_name, username=username,
                         password_hash=hash_password(password), role="admin",
                         is_active=True, account_status="approved")
        db.add(user); db.commit()
        print("First administrator created. Remove the bootstrap password from backend/.env now.")
    finally:
        db.close()

if __name__ == "__main__":
    main()
