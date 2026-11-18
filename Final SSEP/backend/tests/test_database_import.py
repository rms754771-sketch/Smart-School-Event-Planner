"""Temporary-database coverage for safe CSV validation and imports."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

BACKEND_DIR = Path(__file__).resolve().parents[1]
AUTHORITATIVE_CSV_DIR = Path(r"C:\Users\Admin\Documents\Sashwat\Yashraj")
CSV_NAMES = (
    "academics_calendar.csv",
    "classes_sections.csv",
    "school_info.csv",
    "staffs.csv",
    "timetable_entries.csv",
    "venue.csv",
)
sys.path.insert(0, str(BACKEND_DIR))

from database import Base
from database_import import ImportSafetyError, run_import
from main import initialize_database
from models import Staff


@pytest.fixture

def csv_copy(tmp_path):
    csv_dir = tmp_path / "csv"
    csv_dir.mkdir()
    for name in CSV_NAMES:
        shutil.copyfile(AUTHORITATIVE_CSV_DIR / name, csv_dir / name)
    return csv_dir


def _engine(path: Path):
    return create_engine(
        f"sqlite:///{path.as_posix()}",
        connect_args={"check_same_thread": False},
    )


def test_main_import_has_no_database_writes(tmp_path):
    database_path = tmp_path / "import_must_not_create.db"
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite:///{database_path.as_posix()}"
    env["GEMINI_API_KEY"] = ""
    env["WEATHERAPI_KEY"] = ""

    completed = subprocess.run(
        [sys.executable, "-c", "import main"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert not database_path.exists()


def test_all_models_register_and_explicit_initialization_creates_tables(tmp_path):
    engine = _engine(tmp_path / "models.db")
    expected_tables = {
        "events", "school_schedules", "event_templates", "chat_history", "admin_users",
        "school_info", "staff", "class_sections", "academic_calendar", "venues",
        "timetable_entries",
    }
    try:
        assert set(Base.metadata.tables) == expected_tables
        assert inspect(engine).get_table_names() == []
        initialize_database(bind=engine, seed=False)
        assert set(inspect(engine).get_table_names()) == expected_tables
    finally:
        engine.dispose()


def test_csv_validation_uses_authoritative_classes_and_blocks_calendar(csv_copy, tmp_path):
    engine = _engine(tmp_path / "validation.db")
    try:
        report = run_import(
            f"sqlite:///{(tmp_path / 'validation.db').as_posix()}",
            csv_copy,
            engine=engine,
        )
        assert sum(file.rows for file in report.files.values()) == 579
        assert report.files["academic_calendar"].rows == 23
        assert report.files["academic_calendar"].invalid_rows == 23
        assert report.files["academic_calendar"].planned_inserts == 0
        assert any("blocked" in reason.lower() for reason in report.files["academic_calendar"].blocked)
        assert report.files["class_sections"].rows == 12
        assert report.files["class_sections"].valid_rows == 12
        assert not any(
            row.values["class_name"] == "12" and row.values["section_name"] == "B"
            for row in report.files["class_sections"]._records
        )
        assert report.files["staff"].valid_rows == 22
        assert report.files["staff"].planned_inserts == 0
        assert report.files["staff"].default_decisions_needed == {"is_active": 22}
        assert report.files["timetable_entries"].valid_rows == 504
        assert report.files["timetable_entries"].planned_inserts == 504
        assert report.files["venues"].valid_rows == 17
        assert report.files["venues"]._records[0].values["is_available"] is True
        assert report.files["venues"]._records[3].values["is_available"] is False
        assert inspect(engine).get_table_names() == []
    finally:
        engine.dispose()


def test_dry_run_does_not_create_tables_or_change_records(csv_copy, tmp_path):
    path = tmp_path / "dry_run.db"
    engine = _engine(path)
    try:
        engine.connect().close()
        before = path.read_bytes()
        report = run_import(
            f"sqlite:///{path.as_posix()}",
            csv_copy,
            engine=engine,
        )
        after = path.read_bytes()
        assert report.applied is False
        assert report.existing_tables == []
        assert len(report.missing_tables) == 11
        assert report.files["class_sections"].planned_inserts == 12
        assert report.files["school_info"].planned_inserts == 1
        assert report.files["staff"].planned_inserts == 0
        assert report.files["venues"].planned_inserts == 17
        assert before == after
        assert inspect(engine).get_table_names() == []
    finally:
        engine.dispose()


def test_apply_and_repeated_import_are_idempotent(csv_copy, tmp_path):
    path = tmp_path / "apply.db"
    engine = _engine(path)
    selected = {"class_sections", "staff", "venues"}
    target = f"sqlite:///{path.as_posix()}"
    try:
        first = run_import(
            target,
            csv_copy,
            apply=True,
            selected_tables=selected,
            allow_model_defaults=True,
            engine=engine,
        )
        assert first.applied is True
        assert first.errors == []
        assert first.files["class_sections"].planned_inserts == 12
        assert first.files["staff"].planned_inserts == 22
        assert first.files["staff"].defaults_applied == {"is_active=True": 22}
        assert first.files["venues"].planned_inserts == 17
        assert set(inspect(engine).get_table_names()) == {"class_sections", "staff", "venues"}
        with Session(engine) as session:
            assert session.query(Staff).filter(Staff.is_active.is_(True)).count() == 22

        repeated = run_import(
            target,
            csv_copy,
            apply=True,
            selected_tables=selected,
            allow_model_defaults=True,
            engine=engine,
        )
        assert repeated.applied is True
        assert repeated.files["class_sections"].planned_inserts == 0
        assert repeated.files["class_sections"].planned_skips == 12
        assert repeated.files["staff"].planned_inserts == 0
        assert repeated.files["staff"].planned_skips == 22
        assert repeated.files["venues"].planned_inserts == 0
        assert repeated.files["venues"].planned_skips == 17
    finally:
        engine.dispose()


def test_invalid_csv_prevents_selected_table_apply(csv_copy, tmp_path):
    classes_path = csv_copy / "classes_sections.csv"
    classes_path.write_text(
        classes_path.read_text(encoding="utf-8").replace(",32\n", ",not-an-integer\n", 1),
        encoding="utf-8",
    )
    path = tmp_path / "invalid.db"
    engine = _engine(path)
    try:
        report = run_import(
            f"sqlite:///{path.as_posix()}",
            csv_copy,
            apply=True,
            selected_tables={"class_sections"},
            engine=engine,
        )
        assert report.applied is False
        assert report.errors
        assert report.files["class_sections"].invalid_rows == 1
        assert report.files["class_sections"].planned_inserts == 0
        assert inspect(engine).get_table_names() == []
    finally:
        engine.dispose()


def test_academic_calendar_cannot_be_applied(csv_copy, tmp_path):
    engine = _engine(tmp_path / "calendar.db")
    try:
        report = run_import(
            f"sqlite:///{(tmp_path / 'calendar.db').as_posix()}",
            csv_copy,
            apply=True,
            selected_tables={"academic_calendar"},
            engine=engine,
        )
        assert report.applied is False
        assert report.errors
        assert "start_date" in " ".join(report.files["academic_calendar"].validation_errors)
        assert inspect(engine).get_table_names() == []
    finally:
        engine.dispose()


def test_apply_refuses_production_database(csv_copy):
    production_url = f"sqlite:///{(BACKEND_DIR / 'school_events.db').as_posix()}"
    with pytest.raises(ImportSafetyError, match="Refusing to apply"):
        run_import(
            production_url,
            csv_copy,
            apply=True,
            selected_tables={"class_sections"},
        )
