"""Add/upgrade only admin_users. Back up the database before running."""
from pathlib import Path
from dotenv import load_dotenv
from sqlalchemy import inspect, text
load_dotenv(Path(__file__).with_name(".env"))
from database import engine
from models import AdminUser

def main():
    inspector = inspect(engine)
    if "admin_users" not in inspector.get_table_names():
        AdminUser.__table__.create(bind=engine, checkfirst=True)
        print("Created admin_users.")
        return
    columns = {column["name"] for column in inspector.get_columns("admin_users")}
    if "account_status" not in columns:
        with engine.begin() as connection:
            connection.execute(text(
                "ALTER TABLE admin_users ADD COLUMN account_status VARCHAR(20) NOT NULL DEFAULT 'approved'"
            ))
            connection.execute(text(
                "UPDATE admin_users SET account_status = CASE WHEN is_active = 1 THEN 'approved' ELSE 'pending' END"
            ))
        print("Added account_status; existing active users remain approved.")
    else:
        print("admin_users already has account_status; no schema change needed.")

if __name__ == "__main__":
    main()
