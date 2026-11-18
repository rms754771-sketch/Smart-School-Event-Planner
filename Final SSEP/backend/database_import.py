"""Validate and safely import school CSV data; dry-run is the default."""

from __future__ import annotations

import argparse
import csv
import json
import os
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from dotenv import load_dotenv
from sqlalchemy import Boolean, Integer, JSON, create_engine, inspect, select
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session

from database import Base
from models import AcademicCalendar, ClassSection, SchoolInfo, Staff, TimetableEntry, Venue


load_dotenv(Path(__file__).with_name(".env"))
DEFAULT_CSV_DIR = Path(r"C:\Users\Admin\Documents\Sashwat\Yashraj")
PRODUCTION_DATABASE_PATH = Path(__file__).with_name("school_events.db").resolve()
DEFAULT_DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./school_events.db")


@dataclass(frozen=True)
class ImportSpec:
    model: type
    filename: str
    key_fields: tuple[str, ...]
    expected_rows: int


SPECS = {
    "academic_calendar": ImportSpec(
        AcademicCalendar, "academics_calendar.csv", ("title", "event_type", "start_date", "end_date"), 23
    ),
    "class_sections": ImportSpec(
        ClassSection, "classes_sections.csv", ("class_name", "section_name"), 12
    ),
    "school_info": ImportSpec(SchoolInfo, "school_info.csv", ("school_name",), 1),
    "staff": ImportSpec(Staff, "staffs.csv", ("full_name", "designation"), 22),
    "timetable_entries": ImportSpec(
        TimetableEntry,
        "timetable_entries.csv",
        ("class_name", "section_name", "day_of_week", "period_number"),
        504,
    ),
    "venues": ImportSpec(Venue, "venue.csv", ("venue_name",), 17),
}


@dataclass
class ValidatedRow:
    row_number: int
    values: dict[str, Any]


@dataclass
class FileResult:
    table: str
    path: str
    rows: int = 0
    valid_rows: int = 0
    invalid_rows: int = 0
    planned_inserts: int = 0
    planned_skips: int = 0
    duplicate_conflicts: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    defaults_applied: dict[str, int] = field(default_factory=dict)
    default_decisions_needed: dict[str, int] = field(default_factory=dict)
    validation_errors: list[str] = field(default_factory=list)
    selected: bool = True
    _records: list[ValidatedRow] = field(default_factory=list, repr=False)


@dataclass
class ImportReport:
    database_target: str
    existing_tables: list[str]
    missing_tables: list[str]
    files: dict[str, FileResult]
    applied: bool = False
    errors: list[str] = field(default_factory=list)


class ImportSafetyError(ValueError):
    """Raised when an import cannot safely target the requested database."""


def _columns(model: type) -> list[Any]:
    return [column for column in model.__table__.columns if column.name != "id"]


def _headers(model: type) -> list[str]:
    return [column.name for column in _columns(model)]


def _is_blank(value: str | None) -> bool:
    return value is None or value.strip() == ""


def _canonical(value: Any) -> Any:
    if isinstance(value, str):
        return value.strip().casefold()
    if isinstance(value, (list, dict)):
        return json.dumps(value, sort_keys=True, ensure_ascii=False)
    return value


def _key(values: dict[str, Any], spec: ImportSpec) -> tuple[Any, ...]:
    return tuple(_canonical(values.get(name)) for name in spec.key_fields)


def _parse_value(column: Any, raw: str, table: str) -> Any:
    value = raw.strip()
    if isinstance(column.type, Boolean):
        mapping = {"yes": True, "true": True, "no": False, "false": False}
        parsed = mapping.get(value.casefold())
        if parsed is None:
            raise ValueError("expected yes/no or true/false")
        return parsed
    if isinstance(column.type, Integer):
        try:
            return int(value)
        except ValueError as exc:
            raise ValueError("expected an integer") from exc
    if isinstance(column.type, JSON):
        try:
            return json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError("expected valid JSON") from exc
    if column.name in {"start_date", "end_date", "event_date"}:
        try:
            parsed_date = datetime.strptime(value, "%Y-%m-%d").date()
        except ValueError as exc:
            raise ValueError("expected an ISO date (YYYY-MM-DD) including a year") from exc
        if parsed_date.isoformat() != value:
            raise ValueError("expected a zero-padded ISO date (YYYY-MM-DD)")
        if table == "academic_calendar":
            return parsed_date.isoformat()
        return value
    if column.name in {"start_time", "end_time"}:
        try:
            parsed_time = datetime.strptime(value, "%H:%M").time()
        except ValueError as exc:
            raise ValueError("expected a 24-hour time (HH:MM)") from exc
        if parsed_time.strftime("%H:%M") != value:
            raise ValueError("expected a zero-padded 24-hour time (HH:MM)")
        return value
    return raw


def _read_file(table: str, spec: ImportSpec, csv_dir: Path) -> FileResult:
    path = csv_dir / spec.filename
    result = FileResult(table=table, path=str(path))
    if not path.is_file():
        result.blocked.append("CSV file does not exist")
        return result

    try:
        with path.open("r", encoding="utf-8-sig", newline="") as source:
            reader = csv.DictReader(source)
            headers = reader.fieldnames or []
            expected_headers = _headers(spec.model)
            if len(headers) != len(set(headers)):
                result.blocked.append("CSV has duplicate header names")
            missing_headers = sorted(set(expected_headers) - set(headers))
            extra_headers = sorted(set(headers) - set(expected_headers))
            if missing_headers:
                result.blocked.append("Missing columns: " + ", ".join(missing_headers))
            if extra_headers:
                result.blocked.append("Unexpected columns: " + ", ".join(extra_headers))

            rows = list(reader)
    except (OSError, UnicodeError, csv.Error) as exc:
        result.blocked.append(f"Could not read CSV: {exc}")
        return result

    result.rows = len(rows)
    if result.rows != spec.expected_rows:
        result.blocked.append(
            f"Expected {spec.expected_rows} records; found {result.rows}"
        )

    if result.blocked and (not headers or set(headers) != set(_headers(spec.model))):
        result.invalid_rows = result.rows
        return result

    columns = {column.name: column for column in _columns(spec.model)}
    seen_keys: dict[tuple[Any, ...], ValidatedRow] = {}
    collided_keys: set[tuple[Any, ...]] = set()
    exact_rows: set[tuple[tuple[str, str], ...]] = set()
    invalid_numbers: set[int] = set()
    parsed_rows: list[ValidatedRow] = []

    for row_number, raw_row in enumerate(rows, start=2):
        values: dict[str, Any] = {}
        errors: list[str] = []
        if None in raw_row:
            errors.append("row contains extra values beyond the header")
        for name in _headers(spec.model):
            raw_value = raw_row.get(name)
            column = columns[name]
            if _is_blank(raw_value):
                if name == "is_active" and table == "staff":
                    result.default_decisions_needed[name] = (
                        result.default_decisions_needed.get(name, 0) + 1
                    )
                    values[name] = None
                elif not column.nullable and column.default is None and column.server_default is None:
                    errors.append(f"missing required field {name}")
                else:
                    values[name] = None
                continue
            try:
                values[name] = _parse_value(column, raw_value, table)
            except ValueError as exc:
                errors.append(f"{name}: {exc}")

        for key_field in spec.key_fields:
            if values.get(key_field) is None:
                if not any(f"{key_field}" in message for message in errors):
                    errors.append(f"missing candidate-key field {key_field}")

        if table == "academic_calendar":
            start = values.get("start_date")
            end = values.get("end_date")
            if start and end and date.fromisoformat(end) < date.fromisoformat(start):
                errors.append("end_date precedes start_date")

        if errors:
            invalid_numbers.add(row_number)
            result.validation_errors.extend(
                f"CSV row {row_number}: {message}" for message in errors
            )
            continue

        raw_signature = tuple(sorted((name, value or "") for name, value in raw_row.items()))
        key = _key(values, spec)
        if raw_signature in exact_rows:
            result.planned_skips += 1
            continue
        exact_rows.add(raw_signature)

        prior = seen_keys.get(key)
        if key in collided_keys:
            invalid_numbers.add(row_number)
            continue
        if prior is not None:
            invalid_numbers.update((row_number, prior.row_number))
            parsed_rows = [entry for entry in parsed_rows if entry.row_number != prior.row_number]
            result.duplicate_conflicts.append(
                f"CSV rows {prior.row_number} and {row_number} share candidate key {key!r} with different data"
            )
            seen_keys.pop(key, None)
            collided_keys.add(key)
            continue

        record = ValidatedRow(row_number=row_number, values=values)
        seen_keys[key] = record
        parsed_rows.append(record)

    if table == "timetable_entries":
        groups: dict[tuple[str | None, str | None, str | None], list[ValidatedRow]] = {}
        for record in parsed_rows:
            group = tuple(record.values.get(name) for name in ("class_name", "section_name", "day_of_week"))
            groups.setdefault(group, []).append(record)
        for group, records in groups.items():
            periods = [record.values.get("period_number") for record in records]
            if len(periods) != 7 or set(periods) != set(range(1, 8)):
                invalid_numbers.update(record.row_number for record in records)
                result.validation_errors.append(
                    f"Timetable group {group!r} must contain periods 1 through 7 exactly once"
                )
        parsed_rows = [record for record in parsed_rows if record.row_number not in invalid_numbers]

    result.invalid_rows = len(invalid_numbers)
    result.valid_rows = result.rows - result.invalid_rows
    result._records = parsed_rows

    if result.validation_errors or result.duplicate_conflicts:
        result.blocked.append("One or more rows have invalid values or ambiguous duplicate keys")
    if table == "academic_calendar" and result.invalid_rows:
        result.blocked.append(
            "Academic calendar is blocked until every required start date has a year and valid date"
        )
    return result


def _database_path(database_url: str) -> Path | None:
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        return None
    path = Path(url.database)
    return path.resolve() if path.is_absolute() else (Path.cwd() / path).resolve()


def _readonly_engine(database_url: str) -> Engine | None:
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite":
        raise ImportSafetyError("Only SQLite targets are supported by this importer")
    path = _database_path(database_url)
    if path is None or not path.is_file():
        return None
    uri = f"file:{quote(path.as_posix(), safe='/:')}?mode=ro"
    return create_engine(
        "sqlite://",
        creator=lambda: sqlite3.connect(uri, uri=True, check_same_thread=False),
    )


def _tables(engine: Engine | None) -> set[str]:
    if engine is None:
        return set()
    return set(inspect(engine).get_table_names())


def _row_matches(existing: Any, values: dict[str, Any]) -> bool:
    return all(_canonical(getattr(existing, name)) == _canonical(value) for name, value in values.items())


def run_import(
    database_url: str,
    csv_dir: str | Path = DEFAULT_CSV_DIR,
    *,
    apply: bool = False,
    selected_tables: set[str] | None = None,
    allow_model_defaults: bool = False,
    engine: Engine | None = None,
) -> ImportReport:
    """Validate all CSVs, plan deterministic inserts, and optionally apply to SQLite."""
    if make_url(database_url).get_backend_name() != "sqlite":
        raise ImportSafetyError("Only SQLite targets are supported by this importer")
    if apply and _database_path(database_url) == PRODUCTION_DATABASE_PATH:
        raise ImportSafetyError(
            "Refusing to apply to the production school_events.db; no production authorization is implemented"
        )
    if engine is not None:
        engine_target = _database_path(engine.url.render_as_string(hide_password=False))
        if engine_target != _database_path(database_url):
            raise ImportSafetyError("The supplied engine does not match the reported database target")
        if apply and engine_target == PRODUCTION_DATABASE_PATH:
            raise ImportSafetyError(
                "Refusing to apply to the production school_events.db; no production authorization is implemented"
            )
    unknown_tables = (selected_tables or set()) - set(SPECS)
    if unknown_tables:
        raise ValueError("Unknown import table(s): " + ", ".join(sorted(unknown_tables)))

    owns_engine = engine is None
    target_engine = engine
    if target_engine is None:
        target_engine = create_engine(database_url) if apply else _readonly_engine(database_url)

    try:
        existing = _tables(target_engine)
        model_tables = set(Base.metadata.tables)
        report = ImportReport(
            database_target=database_url,
            existing_tables=sorted(existing),
            missing_tables=sorted(model_tables - existing),
            files={},
        )
        csv_root = Path(csv_dir)
        selected = selected_tables if selected_tables is not None else set(SPECS)
        for table, spec in SPECS.items():
            file_result = _read_file(table, spec, csv_root)
            file_result.selected = table in selected
            report.files[table] = file_result

        for table, spec in SPECS.items():
            result = report.files[table]
            if not result.selected or result.blocked:
                continue
            if result.default_decisions_needed and not allow_model_defaults:
                count = result.default_decisions_needed.get("is_active", 0)
                result.blocked.append(
                    f"{count} blank Staff.is_active values require explicit --apply-model-defaults approval"
                )
                continue
            if allow_model_defaults and result.default_decisions_needed:
                count = result.default_decisions_needed.get("is_active", 0)
                result.defaults_applied["is_active=True"] = count
                for record in result._records:
                    if record.values.get("is_active") is None:
                        record.values["is_active"] = True

            known: dict[tuple[Any, ...], list[Any]] = {}
            if table in existing and target_engine is not None:
                with Session(target_engine) as session:
                    stored_rows = session.scalars(select(spec.model)).all()
                for row in stored_rows:
                    values = {name: getattr(row, name) for name in _headers(spec.model)}
                    known.setdefault(_key(values, spec), []).append(row)

            candidates: list[ValidatedRow] = []
            conflict = False
            for record in result._records:
                key = _key(record.values, spec)
                prior_rows = known.get(key, [])
                if len(prior_rows) > 1:
                    result.duplicate_conflicts.append(
                        f"Database contains multiple {table} rows for candidate key {key!r}"
                    )
                    conflict = True
                elif prior_rows:
                    if _row_matches(prior_rows[0], record.values):
                        result.planned_skips += 1
                    else:
                        result.duplicate_conflicts.append(
                            f"Candidate key {key!r} already exists with different values; existing row was not changed"
                        )
                        conflict = True
                else:
                    candidates.append(record)

            if conflict:
                result.blocked.append("Conflicting existing candidate key(s); table inserts withheld")
            else:
                result.planned_inserts = len(candidates)
                result._records = candidates

        blocked_selected = [
            result for result in report.files.values() if result.selected and result.blocked
        ]
        if apply and blocked_selected:
            report.errors.append(
                "Apply refused because selected CSV table(s) are blocked: "
                + ", ".join(result.table for result in blocked_selected)
            )
            return report

        if apply and target_engine is not None:
            to_create = [
                SPECS[result.table].model.__table__
                for result in report.files.values()
                if result.selected and result.planned_inserts
            ]
            if to_create:
                with target_engine.begin() as connection:
                    Base.metadata.create_all(bind=connection, tables=to_create)
                    for result in report.files.values():
                        if not result.selected or not result.planned_inserts:
                            continue
                        model = SPECS[result.table].model
                        connection.execute(
                            model.__table__.insert(),
                            [record.values for record in result._records],
                        )
            report.applied = True
            updated_tables = _tables(target_engine)
            report.existing_tables = sorted(updated_tables)
            report.missing_tables = sorted(model_tables - updated_tables)
        return report
    finally:
        if owns_engine and target_engine is not None:
            target_engine.dispose()


def format_report(report: ImportReport) -> str:
    lines = [
        f"Database target: {report.database_target}",
        "Existing tables: " + (", ".join(report.existing_tables) or "none"),
        "Missing tables: " + (", ".join(report.missing_tables) or "none"),
    ]
    for result in report.files.values():
        lines.extend(
            [
                f"\n{result.table} ({result.path})",
                f"  rows={result.rows}; valid={result.valid_rows}; invalid={result.invalid_rows}; "
                f"planned inserts={result.planned_inserts}; planned skips={result.planned_skips}; "
                f"duplicate conflicts={len(result.duplicate_conflicts)}; "
                f"validation errors={len(result.validation_errors)}",
            ]
        )
        if result.default_decisions_needed:
            count = result.default_decisions_needed.get("is_active", 0)
            approval = "approved" if result.defaults_applied else "requires --apply-model-defaults"
            lines.append(
                f"  model defaults: Staff.is_active=True for {count} rows ({approval})"
            )
        for error in result.validation_errors:
            lines.append("  validation: " + error)
        for conflict in result.duplicate_conflicts:
            lines.append("  duplicate conflict: " + conflict)
        for reason in result.blocked:
            lines.append("  BLOCKED: " + reason)
    if report.errors:
        lines.extend("ERROR: " + error for error in report.errors)
    lines.append("Apply performed: " + ("yes" if report.applied else "no"))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="validate and report without writing (default)")
    mode.add_argument("--apply", action="store_true", help="explicitly apply eligible rows to a non-production SQLite database")
    parser.add_argument("--database-url", default=DEFAULT_DATABASE_URL)
    parser.add_argument("--csv-dir", type=Path, default=DEFAULT_CSV_DIR)
    parser.add_argument(
        "--tables",
        help="comma-separated table names to include; useful for an explicitly scoped import",
    )
    parser.add_argument(
        "--apply-model-defaults",
        action="store_true",
        help="explicitly apply declared model defaults to blank imported values",
    )
    args = parser.parse_args(argv)
    selected = None
    if args.tables:
        selected = {name.strip() for name in args.tables.split(",") if name.strip()}

    try:
        report = run_import(
            args.database_url,
            args.csv_dir,
            apply=args.apply,
            selected_tables=selected,
            allow_model_defaults=args.apply_model_defaults,
        )
    except (ImportSafetyError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(format_report(report))
    return 2 if report.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
