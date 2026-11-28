import json
import logging
import os
from datetime import date
from starlette.requests import Request
from starlette.responses import JSONResponse
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from google.genai import errors
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from database import Base, SessionLocal, engine, get_db
from gemini_service import (
    analyze_timetable_images,
    chat_with_gemini,
    generate_event_plan,
)
from auth_service import (
    auth_secret_configured,
    create_token,
    hash_password,
    verify_password,
    verify_token,
)
from models import (
    AcademicCalendar,
    AdminUser,
    ChatMessage,
    ClassSection,
    Event,
    EventTemplate,
    SchoolInfo,
    SchoolSchedule,
    Staff,
    TimetableEntry,
    Venue,
)
from scheduler import check_conflicts
from schemas import (
    ALLOWED_STAFF_ROLES,
    UserRegisterRequest,
    AccountRequestResponse,
    ChatRequest,
    EventCreate,
    EventUpdate,
    TimetableAnalysisResponse,
    TimetableSchedule,
)
from weather_service import get_weather


logger = logging.getLogger(__name__)

TIMETABLE_MAX_FILE_BYTES = 10 * 1024 * 1024
TIMETABLE_MAX_TOTAL_BYTES = 25 * 1024 * 1024
TIMETABLE_MAX_IMAGES = 10
TIMETABLE_IMAGE_TYPES = {
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/gif",
}

EVENT_TYPES = [
    "Sports Day",
    "Annual Function",
    "Science Exhibition",
    "Debate / MUN",
    "Cultural Fest",
    "School Assembly",
    "Workshop",
    "Field Trip",
    "Other",
]

def startup_self_check():
    try:
        if not auth_secret_configured():
            logger.error("STARTUP CHECK: SSEP_AUTH_SECRET is missing or shorter than 32 characters - login will fail.")
        if "admin_users" not in sa_inspect(engine).get_table_names():
            logger.error("STARTUP CHECK: table admin_users not found in %s - login will fail.", engine.url.render_as_string(hide_password=True))
        else:
            logger.warning("Startup check passed: signing secret present and admin_users table found (%s).",
                           engine.url.render_as_string(hide_password=True))
    except Exception:
        logger.exception("Startup check could not complete")


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    startup_self_check()
    yield

app = FastAPI(title="Smart School Event Planner", version="0.1.0", lifespan=lifespan)

# Netlify hosts the static frontend; configure the exact deployed Netlify origin(s)
# in SSEP_CORS_ORIGINS, comma-separated. Do not use '*' with authenticated APIs.
_cors_origins = [origin.strip().rstrip("/") for origin in os.getenv("SSEP_CORS_ORIGINS", "").split(",") if origin.strip()]
if _cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Accept"],
    )


@app.middleware("http")
async def require_approved_account(request: Request, call_next):
    path = request.url.path
    if (request.method == "OPTIONS" or not path.startswith("/api/") or path in {"/api/health", "/api/auth/login", "/api/auth/register", "/api/staff-roles"}
            or os.getenv("SSEP_AUTH_REQUIRED", "true").lower() in {"0", "false", "no"}):
        return await call_next(request)
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        return JSONResponse({"detail": "Authentication required."}, status_code=401)
    payload = verify_token(header[7:].strip())
    if not payload:
        return JSONResponse({"detail": "Invalid or expired session."}, status_code=401)
    db = SessionLocal()
    try:
        user = db.query(AdminUser).filter(AdminUser.id == payload.get("sub")).first()
        if not user or not user.is_active or user.account_status != "approved":
            return JSONResponse({"detail": "This account is not approved or active."}, status_code=403)
        request.state.current_user = user
        return await call_next(request)
    finally:
        db.close()


def require_admin(request: Request):
    user = getattr(request.state, "current_user", None)
    if not user or user.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator permission required.")
    return user


@app.get("/api/staff-roles")
def list_staff_roles():
    return ALLOWED_STAFF_ROLES


@app.post("/api/auth/register", status_code=202)
def register_account(payload: UserRegisterRequest, db: Session = Depends(get_db)):
    full_name = str(payload.full_name).strip()
    username = str(payload.username).strip().lower()
    password = str(payload.password)
    staff_role = str(payload.staff_role)

    if not full_name or len(full_name) > 150:
        raise HTTPException(status_code=422, detail="Enter your full name (maximum 150 characters).")
    if not username or len(username) > 80 or not username.replace("_", "").replace("-", "").isalnum():
        raise HTTPException(status_code=422, detail="Username must use letters, numbers, hyphens or underscores.")
    try:
        password_hash = hash_password(password)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    try:
        if db.query(AdminUser).filter(AdminUser.username == username).first():
            raise HTTPException(status_code=409, detail="That username is already registered.")
        user = AdminUser(full_name=full_name, username=username, password_hash=password_hash,
                         role="staff", staff_role=staff_role, is_active=False, account_status="pending")
        db.add(user)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        logger.exception("Registration failed: database error")
        raise HTTPException(status_code=503, detail="The school database could not save your request. Please tell the administrator.")
    return {"message": "Account request submitted. An administrator must approve it before you can log in."}


@app.post("/api/auth/login")
def login(payload: dict, db: Session = Depends(get_db)):
    username = str(payload.get("username", "")).strip().lower()
    password = str(payload.get("password", ""))
    try:
        user = db.query(AdminUser).filter(AdminUser.username == username).first()
    except SQLAlchemyError:
        logger.exception("Login failed: the account table could not be read")
        raise HTTPException(status_code=503, detail="The school database could not be read.")
    if not user or not verify_password(password, user.password_hash):
        raise HTTPException(status_code=401, detail="Incorrect username or password.")
    if not user.is_active or user.account_status != "approved":
        raise HTTPException(status_code=403, detail="Your account is pending administrator approval or has been rejected.")
    try:
        token = create_token(user.id, user.username, user.role)
    except RuntimeError as exc:
        logger.error("Authentication configuration error: %s", exc)
        raise HTTPException(status_code=503, detail="Login service is not configured.")
    return {"access_token": token, "token_type": "bearer",
            "user": {"username": user.username, "full_name": user.full_name, "role": user.role, "staff_role": user.staff_role}}


@app.get("/api/admin/account-requests", response_model=list[AccountRequestResponse])
def list_account_requests(request: Request, db: Session = Depends(get_db)):
    require_admin(request)
    rows = db.query(AdminUser).filter(AdminUser.account_status == "pending").order_by(AdminUser.created_at).all()
    return [
        {
            "id": u.id,
            "full_name": u.full_name,
            "username": u.username,
            "staff_role": getattr(u, "staff_role", "Teaching Staff"),
            "account_status": u.account_status,
        }
        for u in rows
    ]


@app.post("/api/admin/account-requests/{user_id}/{decision}")
def decide_account_request(user_id: int, decision: str, request: Request, db: Session = Depends(get_db)):
    require_admin(request)
    if decision not in {"approve", "reject"}:
        raise HTTPException(status_code=400, detail="Decision must be approve or reject.")
    user = db.query(AdminUser).filter(AdminUser.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Account request not found.")
    if user.role == "admin":
        raise HTTPException(status_code=400, detail="Administrator accounts cannot be changed here.")
    user.account_status = "approved" if decision == "approve" else "rejected"
    user.is_active = decision == "approve"
    db.commit()
    return {"success": True, "status": user.account_status}


def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema

    openapi_schema = get_openapi(
        title=app.title,
        version=app.version,
        routes=app.routes,
    )

    schema_name = "Body_analyze_timetable_api_timetable_analyze_post"
    image_schema = (
        openapi_schema.get("components", {})
        .get("schemas", {})
        .get(schema_name, {})
        .get("properties", {})
        .get("images", {})
    )

    if image_schema:
        image_schema["items"] = {
            "type": "string",
            "format": "binary",
        }

    app.openapi_schema = openapi_schema
    return app.openapi_schema


app.openapi = custom_openapi


def seed_data(bind=None):
    db = SessionLocal() if bind is None else Session(bind=bind)
    try:
        if db.query(EventTemplate).count() == 0:
            defaults = {
                "Sports Day": (
                    "Outdoor",
                    ["Whistle", "Sports equipment", "PA system", "Water stations"],
                    ["First-aid kit", "On-duty medical staff", "Ice packs"],
                    ["Confirm grounds", "Prepare stations", "Test PA", "Arrange hydration"],
                ),
                "Annual Function": (
                    "Indoor",
                    ["Stage", "Sound system", "Microphones", "Lighting", "Chairs"],
                    ["First-aid kit", "On-duty medical staff"],
                    ["Confirm performances", "Prepare stage", "Test audio and lights"],
                ),
                "Science Exhibition": (
                    "Indoor",
                    ["Display tables", "Extension boards", "Projectors", "Labels"],
                    ["First-aid kit", "Fire safety equipment"],
                    ["Allocate stalls", "Electrical safety check", "Prepare labels"],
                ),
                "Debate / MUN": (
                    "Indoor",
                    ["Podium", "Microphones", "Timer", "Placards", "Stationery"],
                    ["First-aid kit"],
                    ["Prepare layout", "Print placards", "Test audio"],
                ),
                "Cultural Fest": (
                    "Indoor",
                    ["Stage", "Sound system", "Lighting", "Chairs"],
                    ["First-aid kit", "On-duty medical staff"],
                    ["Confirm performances", "Check audio", "Prepare backstage"],
                ),
                "School Assembly": (
                    "Outdoor",
                    ["Microphone", "PA system", "Podium", "Seating"],
                    ["First-aid kit"],
                    ["Confirm programme", "Test PA", "Arrange seating"],
                ),
                "Workshop": (
                    "Indoor",
                    ["Projector", "Whiteboard", "Tables", "Stationery"],
                    ["First-aid kit"],
                    ["Confirm facilitator", "Arrange materials"],
                ),
                "Field Trip": (
                    "Outdoor",
                    ["Transport checklist", "Attendance list", "Permission slips", "Water"],
                    ["First-aid kit", "Emergency contacts"],
                    ["Confirm permissions", "Verify transport"],
                ),
                "Other": (
                    "Indoor",
                    ["Tables", "Chairs", "PA system as needed"],
                    ["First-aid kit"],
                    ["Confirm venue", "Prepare equipment"],
                ),
            }

            for name, (setting, equipment, medical, checklist) in defaults.items():
                db.add(
                    EventTemplate(
                        event_type=name,
                        default_indoor_outdoor=setting,
                        required_equipment=equipment,
                        required_medical=medical,
                        preparation_checklist=checklist,
                    )
                )

        if db.query(SchoolSchedule).count() == 0:
            for day_name in [
                "Monday",
                "Tuesday",
                "Wednesday",
                "Thursday",
                "Friday",
                "Saturday",
            ]:
                slots = [
                    ("08:00", "08:45", "Period 1"),
                    ("08:45", "09:30", "Period 2"),
                    ("09:30", "09:45", "Short Break"),
                    ("09:45", "10:30", "Period 3"),
                    ("10:30", "11:15", "Period 4"),
                    ("11:15", "11:45", "Lunch"),
                    ("11:45", "12:30", "Period 5"),
                    ("12:30", "13:15", "Period 6"),
                ]
                for start_time, end_time, routine_type in slots:
                    db.add(
                        SchoolSchedule(
                            day_of_week=day_name,
                            start_time=start_time,
                            end_time=end_time,
                            routine_type=routine_type,
                            description="SAMPLE timetable — edit to match school.",
                        )
                    )

        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Starter data initialization failed")
        raise
    finally:
        db.close()


def initialize_database(bind=engine, seed=True):
    Base.metadata.create_all(bind=bind)
    if seed:
        seed_data(bind=bind)


def serialize(event):
    return {
        "id": event.id,
        "event_name": event.event_name,
        "event_type": event.event_type,
        "venue": event.venue,
        "event_date": event.event_date,
        "start_time": event.start_time,
        "duration_minutes": event.duration_minutes,
        "indoor_outdoor": event.indoor_outdoor,
        "status": event.status,
        "generated_plan": event.generated_plan,
    }


def has_weather_risk(weather):
    if not weather or not weather.get("available"):
        return False

    condition = str(weather.get("condition", "")).lower()
    chance_of_rain = weather.get("chance_of_rain", 0) or 0

    return chance_of_rain >= 60 or any(
        term in condition for term in ("storm", "thunder", "heavy rain")
    )


def fallback_plan(event, template, conflicts, weather):
    equipment = (
        template.required_equipment
        if template
        else ["Tables", "Chairs", "PA system as needed"]
    )
    medical = (
        template.required_medical if template else ["First-aid kit"]
    )
    checklist = (
        template.preparation_checklist
        if template
        else ["Confirm venue", "Prepare equipment"]
    )

    weather_text = weather.get(
        "condition",
        weather.get("message", "Weather data unavailable"),
    )
    if (
        event.indoor_outdoor == "Outdoor"
        and (weather.get("chance_of_rain", 0) or 0) >= 50
    ):
        weather_text += " — consider an indoor backup."

    lines = [
        f"# {event.event_name} — Event Plan",
        "",
        f"**Type:** {event.event_type}",
        f"**Date:** {event.event_date} | **Time:** {event.start_time} | "
        f"**Duration:** {event.duration_minutes} minutes",
        f"**Venue:** {event.venue} | **Setting:** {event.indoor_outdoor} | "
        f"**Status:** {event.status}",
        "",
        "## Equipment checklist",
    ]
    lines += [f"- [ ] {item}" for item in equipment]
    lines += ["", "## Medical preparedness"]
    lines += [f"- [ ] {item}" for item in medical]
    lines += ["", "## Preparation checklist"]
    lines += [f"- [ ] {item}" for item in checklist]
    lines += ["", "## Schedule review"]
    lines += (
        [f"- ⚠️ {item}" for item in conflicts]
        if conflicts
        else ["- No timetable overlap detected in the sample schedule."]
    )
    lines += [
        "",
        "## Weather",
        f"- {weather_text}",
        "",
        "## Suggested execution flow",
        "- T−60 min: Setup and equipment checks.",
        "- T−30 min: Brief coordinators and verify safety arrangements.",
        "- T−10 min: Final venue readiness check.",
        "- Event start: Begin approved programme.",
        "- Event end: Pack equipment and inspect venue.",
    ]
    return "\n".join(lines)


@app.get("/api/health")
def health():
    return {"status": "ok", "app": "Smart School Event Planner"}


@app.get("/api/event-types")
def event_types():
    return EVENT_TYPES


@app.get("/api/dashboard")
def dashboard(db: Session = Depends(get_db)):
    all_events = db.query(Event).order_by(
        Event.event_date,
        Event.start_time,
    ).all()
    today = date.today().isoformat()

    return {
        "total_events": len(all_events),
        "drafts": sum(event.status == "Draft" for event in all_events),
        "confirmed": sum(event.status == "Confirmed" for event in all_events),
        "upcoming": [
            serialize(event)
            for event in all_events
            if event.event_date >= today and event.status == "Confirmed"
        ][:8],
    }


@app.get("/api/events")
def list_events(status: str | None = None, db: Session = Depends(get_db)):
    query = db.query(Event)
    if status:
        query = query.filter(Event.status == status)

    return [
        serialize(event)
        for event in query.order_by(Event.event_date.desc()).all()
    ]


@app.get("/api/events/{event_id}")
def get_event(event_id: int, db: Session = Depends(get_db)):
    event = db.query(Event).filter(Event.id == event_id).first()
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found")
    return serialize(event)


@app.post("/api/events")
async def create_event(p: EventCreate, db: Session = Depends(get_db)):
    if p.action not in ("save_draft", "confirm"):
        raise HTTPException(
            status_code=400,
            detail="Action must be save_draft or confirm",
        )

    template = (
        db.query(EventTemplate)
        .filter(EventTemplate.event_type == p.event_type)
        .first()
    )
    conflicts = check_conflicts(
        db,
        p.event_date,
        p.start_time,
        p.duration_minutes,
    )
    weather = await get_weather(p.event_date)
    status = "Draft" if p.action == "save_draft" else "Confirmed"

    if status == "Confirmed" and conflicts:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "Resolve schedule conflicts before confirmation.",
                "conflicts": conflicts,
            },
        )

    if (
        status == "Confirmed"
        and p.indoor_outdoor == "Outdoor"
        and has_weather_risk(weather)
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "message": "Weather risk: review forecast or choose indoor backup before confirming.",
                "weather": weather,
            },
        )

    event = Event(
        **p.model_dump(exclude={"action"}),
        status=status,
    )

    try:
        plan = generate_event_plan(event, template, conflicts, weather)
    except Exception:
        logger.exception("Event plan generation failed")
        plan = None

    event.generated_plan = plan or fallback_plan(
        event,
        template,
        conflicts,
        weather,
    )

    try:
        db.add(event)
        db.commit()
        db.refresh(event)
    except Exception:
        db.rollback()
        logger.exception("Event creation failed")
        raise HTTPException(
            status_code=500,
            detail="The event could not be saved. Please try again.",
        )

    return {
        "event": serialize(event),
        "conflicts": conflicts,
        "weather": weather,
    }


@app.put("/api/events/{event_id}")
async def update_event(
    event_id: int,
    p: EventUpdate,
    db: Session = Depends(get_db),
):
    event = db.query(Event).filter(Event.id == event_id).first()
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found")

    changes = p.model_dump(exclude_unset=True)
    new_status = changes.get("status") or event.status

    schedule_changed = any(
        key in changes
        for key in ("event_date", "start_time", "duration_minutes")
    )
    setting_changed = "indoor_outdoor" in changes

    confirmation_recheck = (
        new_status == "Confirmed"
        and (event.status != "Confirmed" or schedule_changed)
    )
    weather_recheck = (
        new_status == "Confirmed"
        and (
            event.status != "Confirmed"
            or schedule_changed
            or setting_changed
        )
    )

    conflicts = None
    weather = None
    if confirmation_recheck:
        conflicts = check_conflicts(
            db,
            changes.get("event_date") or event.event_date,
            changes.get("start_time") or event.start_time,
            changes.get("duration_minutes") or event.duration_minutes,
            exclude_event_id=event.id,
        )
        if conflicts:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "Resolve schedule conflicts before confirmation.",
                    "conflicts": conflicts,
                },
            )

    new_setting = changes.get("indoor_outdoor", event.indoor_outdoor)

    if weather_recheck and new_setting == "Outdoor":
        event_date = changes.get("event_date") or event.event_date
        weather = await get_weather(event_date)
        if has_weather_risk(weather):
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "Weather risk: review forecast or choose indoor backup before confirming.",
                    "weather": weather,
                },
            )

    try:
        for key, value in changes.items():
            setattr(event, key, value)

        if changes:
            template = (
                db.query(EventTemplate)
                .filter(EventTemplate.event_type == event.event_type)
                .first()
            )

            if conflicts is None:
                conflicts = check_conflicts(
                    db,
                    event.event_date,
                    event.start_time,
                    event.duration_minutes,
                    exclude_event_id=event.id,
                )

            if weather is None:
                weather = await get_weather(event.event_date)

            try:
                plan = generate_event_plan(
                    event, template, conflicts, weather
                )
            except Exception:
                logger.exception("Gemini plan regeneration failed for event %s", event.id)
                plan = None

            event.generated_plan = plan or fallback_plan(
                event, template, conflicts, weather
            )

        db.commit()
        db.refresh(event)

    except Exception:
        db.rollback()
        logger.exception("Event update failed")
        raise HTTPException(
            status_code=500,
            detail="The event could not be updated. Please try again.",
        )

    return serialize(event)


@app.delete("/api/events/{event_id}")
def delete_event(event_id: int, db: Session = Depends(get_db)):
    event = db.query(Event).filter(Event.id == event_id).first()
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found")

    try:
        db.delete(event)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Event deletion failed")
        raise HTTPException(
            status_code=500,
            detail="The event could not be deleted. Please try again.",
        )

    return {"success": True}


@app.get("/api/schedule")
def get_schedule(db: Session = Depends(get_db)):
    return [
        {
            "id": schedule.id,
            "day_of_week": schedule.day_of_week,
            "start_time": schedule.start_time,
            "end_time": schedule.end_time,
            "routine_type": schedule.routine_type,
            "description": schedule.description,
        }
        for schedule in db.query(SchoolSchedule)
        .order_by(SchoolSchedule.day_of_week, SchoolSchedule.start_time)
        .all()
    ]


def _image_signature_is_valid(data, content_type):
    signatures = {
        "image/jpeg": (b"\xff\xd8\xff",),
        "image/png": (b"\x89PNG\r\n\x1a\n",),
        "image/gif": (b"GIF87a", b"GIF89a"),
        "image/webp": (b"RIFF",),
    }

    if content_type not in signatures:
        return False

    if not any(data.startswith(signature) for signature in signatures[content_type]):
        return False

    return (
        content_type != "image/webp"
        or (len(data) >= 12 and data[8:12] == b"WEBP")
    )


def _parse_model_json(text):
    if not isinstance(text, str) or not text.strip():
        raise ValueError("The model returned an empty response.")

    text = text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].strip().lower() in ("```json", "```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()

    return json.loads(text)


@app.post(
    "/api/timetable/analyze",
    response_model=TimetableAnalysisResponse,
)
async def analyze_timetable(
    images: list[UploadFile] = File(...),
    class_name: str = Form(...),
    section: str = Form(...),
    schedule: str = Form(...),
):
    class_name = class_name.strip()
    section = section.strip()

    if not class_name or len(class_name) > 200:
        raise HTTPException(
            status_code=422,
            detail="class_name must be between 1 and 200 characters.",
        )
    if not section or len(section) > 100:
        raise HTTPException(
            status_code=422,
            detail="section must be between 1 and 100 characters.",
        )
    if not images or len(images) > TIMETABLE_MAX_IMAGES:
        raise HTTPException(
            status_code=400,
            detail="Provide between one and ten timetable images.",
        )

    try:
        schedule_data = json.loads(schedule)
        validated_schedule = TimetableSchedule.model_validate(schedule_data)
    except (json.JSONDecodeError, TypeError, ValueError):
        raise HTTPException(
            status_code=422,
            detail="schedule must be a valid Monday-Saturday seven-period object.",
        )

    image_parts = []
    total_bytes = 0

    for image in images:
        if image.content_type not in TIMETABLE_IMAGE_TYPES:
            raise HTTPException(
                status_code=415,
                detail="Unsupported timetable image type.",
            )

        data = await image.read(TIMETABLE_MAX_FILE_BYTES + 1)
        if not data or len(data) > TIMETABLE_MAX_FILE_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Each timetable image must be no larger than 10 MB.",
            )

        if not _image_signature_is_valid(data, image.content_type):
            raise HTTPException(
                status_code=415,
                detail="Uploaded file content does not match its image type.",
            )

        total_bytes += len(data)
        if total_bytes > TIMETABLE_MAX_TOTAL_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Total timetable image uploads must be no larger than 25 MB.",
            )

        image_parts.append((data, image.content_type))

    try:
        raw_result = analyze_timetable_images(
            image_parts,
            class_name,
            section,
            validated_schedule.model_dump(),
        )
        result = TimetableAnalysisResponse.model_validate(
            _parse_model_json(raw_result)
        )
    except Exception as exc:
        logger.exception("Timetable analysis failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=502,
            detail=(
                "The AI service is temporarily overloaded. Please wait a moment and try again."
                if isinstance(exc, errors.ServerError) and exc.code == 503
                else "Timetable analysis is temporarily unavailable."
            ),
        )

    return result


@app.post("/api/chat")
def chat(p: ChatRequest, db: Session = Depends(get_db)):
    previous_messages = (
        db.query(ChatMessage)
        .order_by(ChatMessage.id.desc())
        .limit(20)
        .all()
    )
    conversation = [
        {"role": row.role, "message": row.message}
        for row in reversed(previous_messages)
    ]

    try:
        db.add(ChatMessage(role="user", message=p.message))
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Could not save user chat message")
        raise HTTPException(
            status_code=500,
            detail="Your message could not be saved. Please try again.",
        )

    try:
        answer = chat_with_gemini(p.message, conversation)
    except Exception as exc:
        logger.warning("Gemini chat request failed (%s)", type(exc).__name__)
        answer = "Gemini request failed. Check the backend configuration and connection."

    try:
        db.add(ChatMessage(role="assistant", message=answer))
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Could not save assistant chat response")
        raise HTTPException(
            status_code=500,
            detail="The assistant response could not be saved.",
        )

    return {"answer": answer}


@app.get("/api/chat/history")
def history(db: Session = Depends(get_db)):
    rows = (
        db.query(ChatMessage)
        .order_by(ChatMessage.id.desc())
        .limit(50)
        .all()
    )
    return [
        {
            "role": row.role,
            "message": row.message,
            "created_at": str(row.created_at),
        }
        for row in reversed(rows)
    ]


@app.get("/api/weather")
async def weather(date: str, location: str | None = None):
    return await get_weather(date, location)


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return Response(status_code=204)


FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
app.mount("/static", StaticFiles(directory=FRONTEND), name="static")


@app.get("/style.css", include_in_schema=False)
def frontend_stylesheet():
    return FileResponse(FRONTEND / "style.css", media_type="text/css")


@app.get("/")
def home():
    return FileResponse(FRONTEND / "index.html")