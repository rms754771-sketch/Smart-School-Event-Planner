"""Tests for the Smart School Event Planner API and navigation wiring."""
import json, os, sys, tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_test_database = tempfile.TemporaryDirectory(prefix="smart-school-event-planner-")
_test_database_path = Path(_test_database.name) / "school_events_test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_test_database_path.as_posix()}"
os.environ["GEMINI_API_KEY"] = ""
os.environ["WEATHERAPI_KEY"] = ""
os.environ["SSEP_AUTH_REQUIRED"] = "false"
os.environ["SSEP_AUTH_SECRET"] = "test-secret-for-smart-school-event-planner-auth"

from fastapi.testclient import TestClient
from main import app
import main as main_module
import weather_service

main_module.initialize_database()
client = TestClient(app)


def teardown_module():
    from database import engine

    engine.dispose()
    _test_database.cleanup()


def test_health():
    assert client.get("/api/health").json()["status"] == "ok"

def test_event_types_seeded():
    types = client.get("/api/event-types").json()
    assert "Annual Function" in types and "Sports Day" in types

def test_frontend_and_assets_served():
    assert client.get("/").status_code == 200
    assert "Smart School Event Planner" in client.get("/").text
    assert client.get("/static/style.css").status_code == 200
    assert "<script" in client.get("/").text

def test_nav_buttons_are_wired():
    """Regression test for the navigation bug: every sidebar nav button must
    carry a data-view that matches an existing view section, and app.js must
    contain the delegated click wiring calling showView."""
    html = client.get("/").text
    assert 'id="nav"' in html
    assert "$$('.nav').forEach((n,i)=>n.addEventListener('click',()=>go(K[i])))" in html
    assert "data-t=" in html

def test_schedule_is_seeded_sample():
    rows = client.get("/api/schedule").json()
    assert len(rows) > 0
    assert all("SAMPLE" in r["description"] for r in rows)

def test_event_workflow_and_conflict_detection():
    payload = {"event_name": "Test Workshop", "event_type": "Workshop",
               "venue": "Hall", "event_date": "2030-01-15", "start_time": "09:00",
               "duration_minutes": 120, "indoor_outdoor": "Indoor"}
    # draft save works and generates a fallback plan
    r = client.post("/api/events", json={**payload, "action": "save_draft"})
    assert r.status_code == 200, r.text
    ev = r.json()["event"]
    assert ev["status"] == "Draft" and "Event Plan" in ev["generated_plan"]
    # confirming an overlapping event on the same day is rejected with 409
    r2 = client.post("/api/events", json={**payload, "action": "confirm"})
    assert r2.status_code == 409
    # confirming at a non-conflicting time works
    r3 = client.post("/api/events", json={**payload, "start_time": "15:00", "action": "confirm"})
    assert r3.status_code == 200 and r3.json()["event"]["status"] == "Confirmed"
    # dashboard counts reflect the new events
    d = client.get("/api/dashboard").json()
    assert d["total_events"] >= 2 and d["confirmed"] >= 1
    # filter + fetch + delete
    assert any(e["id"] == ev["id"] for e in client.get("/api/events", params={"status": "Draft"}).json())
    assert client.get(f"/api/events/{ev['id']}").json()["event_name"] == "Test Workshop"
    assert client.delete(f"/api/events/{ev['id']}").json()["success"] is True
    assert client.get(f"/api/events/{ev['id']}").status_code == 404
    client.delete(f"/api/events/{r3.json()['event']['id']}")

def test_chat_falls_back_gracefully_without_key():
    r = client.post("/api/chat", json={"message": "hello"})
    assert r.status_code == 200
    assert "Gemini is not configured" in r.json()["answer"]
    assert len(client.get("/api/chat/history").json()) >= 2

def test_validation_errors():
    r = client.post("/api/events", json={"event_name": "X"})
    assert r.status_code == 422


def _timetable_schedule():
    return {"days": {day: [{"period": f"Period {i}"} for i in range(1, 8)]
                      for day in ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]}}


def _timetable_form(**overrides):
    form = {"class_name": "Class 8", "section": "A", "schedule": json.dumps(_timetable_schedule())}
    form.update(overrides)
    return form


def _valid_image():
    return b"\x89PNG\r\n\x1a\n" + b"test-image"


def test_timetable_analysis_success_and_contract(monkeypatch):
    result = {"days": {day: ["English"] * 7 for day in _timetable_schedule()["days"]}, "warnings": []}
    monkeypatch.setattr(main_module, "analyze_timetable_images", lambda *args: json.dumps(result))
    response = client.post("/api/timetable/analyze", data=_timetable_form(),
                           files={"images": ("timetable.png", _valid_image(), "image/png")})
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body["days"]) == {"Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"}
    assert all(len(entries) == 7 for entries in body["days"].values())


def test_timetable_missing_image():
    response = client.post("/api/timetable/analyze", data=_timetable_form())
    assert response.status_code in (400, 422)


def test_timetable_invalid_image_type():
    response = client.post("/api/timetable/analyze", data=_timetable_form(),
                           files={"images": ("timetable.txt", b"not-an-image", "text/plain")})
    assert response.status_code == 415


def test_timetable_oversized_image():
    oversized = b"\x89PNG\r\n\x1a\n" + b"x" * (10 * 1024 * 1024)
    response = client.post("/api/timetable/analyze", data=_timetable_form(),
                           files={"images": ("large.png", oversized, "image/png")})
    assert response.status_code == 413


def test_timetable_missing_class_or_section():
    for field in ("class_name", "section"):
        form = _timetable_form(**{field: " "})
        response = client.post("/api/timetable/analyze", data=form,
                               files={"images": ("timetable.png", _valid_image(), "image/png")})
        assert response.status_code == 422


def test_timetable_invalid_gemini_response(monkeypatch):
    monkeypatch.setattr(main_module, "analyze_timetable_images", lambda *args: '{"days": {}}')
    response = client.post("/api/timetable/analyze", data=_timetable_form(),
                           files={"images": ("timetable.png", _valid_image(), "image/png")})
    assert response.status_code == 502
    assert "days" not in response.text


def test_timetable_gemini_failure_is_safe(monkeypatch):
    def fail(*args):
        raise RuntimeError("secret API response")
    monkeypatch.setattr(main_module, "analyze_timetable_images", fail)
    response = client.post("/api/timetable/analyze", data=_timetable_form(),
                           files={"images": ("timetable.png", _valid_image(), "image/png")})
    assert response.status_code == 502
    assert "secret API response" not in response.text


def test_editing_confirmed_event_rechecks_conflicts():
    base = {"event_type": "Workshop", "venue": "Hall", "event_date": "2030-02-05",
            "duration_minutes": 60, "indoor_outdoor": "Indoor"}
    a = client.post("/api/events", json={**base, "event_name": "Event A", "start_time": "14:00", "action": "confirm"})
    b = client.post("/api/events", json={**base, "event_name": "Event B", "start_time": "16:00", "action": "confirm"})
    assert a.status_code == 200 and b.status_code == 200
    a_id, b_id = a.json()["event"]["id"], b.json()["event"]["id"]
    # moving confirmed B onto A's slot must be refused, and B must stay where it was
    r = client.put(f"/api/events/{b_id}", json={"start_time": "14:30"})
    assert r.status_code == 409
    assert client.get(f"/api/events/{b_id}").json()["start_time"] == "16:00"
    # moving B to a free slot is fine (and B does not clash with itself)
    assert client.put(f"/api/events/{b_id}", json={"start_time": "16:30"}).status_code == 200
    # re-sending Confirmed with a rename must not clash with itself
    r = client.put(f"/api/events/{b_id}", json={"status": "Confirmed", "event_name": "Event B renamed"})
    assert r.status_code == 200
    # a draft can move freely, but confirming it onto a taken slot is refused
    c = client.post("/api/events", json={**base, "event_name": "Draft C", "start_time": "14:00", "action": "save_draft"})
    c_id = c.json()["event"]["id"]
    assert client.put(f"/api/events/{c_id}", json={"start_time": "14:15"}).status_code == 200
    assert client.put(f"/api/events/{c_id}", json={"status": "Confirmed"}).status_code == 409
    for i in (a_id, b_id, c_id):
        client.delete(f"/api/events/{i}")


def test_chat_error_does_not_leak_details(monkeypatch):
    def boom(*args):
        raise Exception("SECRET-KEY-123 internal failure")
    monkeypatch.setattr(main_module, "chat_with_gemini", boom)
    r = client.post("/api/chat", json={"message": "hello"})
    assert r.status_code == 200
    assert "Gemini request failed" in r.json()["answer"]
    assert "SECRET-KEY-123" not in r.text
    history = client.get("/api/chat/history").text
    assert "SECRET-KEY-123" not in history


def test_weather_error_does_not_leak_details(monkeypatch):
    from datetime import date
    class BrokenClient:
        def __init__(self, *a, **k):
            raise Exception("https://api.weatherapi.com/v1/forecast.json?key=SECRET-KEY-123")
    monkeypatch.setenv("WEATHERAPI_KEY", "SECRET-KEY-123")
    monkeypatch.setattr(weather_service.httpx, "AsyncClient", BrokenClient)
    r = client.get("/api/weather", params={"date": date.today().isoformat()})
    assert r.status_code == 200
    assert r.json()["available"] is False
    assert "Weather lookup failed" in r.json()["message"]
    assert "SECRET-KEY-123" not in r.text


GOOD = {"event_name": "Validation Test", "event_type": "Workshop", "venue": "Hall",
        "event_date": "2030-03-05", "start_time": "14:00", "duration_minutes": 60,
        "indoor_outdoor": "Indoor", "action": "save_draft"}


def test_create_rejects_bad_input_with_422():
    bad_values = [
        {"event_date": "2030-13-45"}, {"event_date": "05/03/2030"}, {"event_date": "2030-3-5"},
        {"start_time": "25:99"}, {"start_time": "9am"}, {"start_time": "9:00"},
        {"indoor_outdoor": "Underwater"},
        {"event_name": "   "}, {"venue": ""}, {"event_type": " "},
        {"duration_minutes": 0}, {"duration_minutes": 5000},
    ]
    for change in bad_values:
        r = client.post("/api/events", json={**GOOD, **change})
        assert r.status_code == 422, (change, r.status_code, r.text)
    # none of the bad requests may have been saved
    names = [e["event_name"] for e in client.get("/api/events").json()]
    assert "Validation Test" not in names


def test_create_trims_whitespace():
    r = client.post("/api/events", json={**GOOD, "event_name": "  Trim Me  ", "venue": " Hall "})
    assert r.status_code == 200, r.text
    ev = r.json()["event"]
    assert ev["event_name"] == "Trim Me" and ev["venue"] == "Hall"
    client.delete(f"/api/events/{ev['id']}")


def test_update_rejects_bad_values_and_keeps_event_unchanged():
    r = client.post("/api/events", json={**GOOD, "event_name": "Update Target"})
    ev = r.json()["event"]
    url = f"/api/events/{ev['id']}"
    bad_updates = [
        {"event_date": "2030-02-30"}, {"event_date": None}, {"start_time": "99:00"},
        {"start_time": None}, {"event_name": None}, {"event_name": "  "},
        {"duration_minutes": -5}, {"duration_minutes": None},
        {"status": "Archived"}, {"status": None}, {"indoor_outdoor": "Sideways"},
    ]
    for change in bad_updates:
        assert client.put(url, json=change).status_code == 422, change
    after = client.get(url).json()
    assert after["event_date"] == "2030-03-05" and after["start_time"] == "14:00"
    assert after["event_name"] == "Update Target" and after["status"] == "Draft"
    # a valid update still works, and an empty update changes nothing
    assert client.put(url, json={"event_name": "Renamed"}).json()["event_name"] == "Renamed"
    assert client.put(url, json={}).status_code == 200
    client.delete(url)


def test_dashboard_empty_database():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from database import Base, get_db

    with tempfile.TemporaryDirectory(prefix="dashboard-empty-") as temp_dir:
        test_engine = create_engine(
            f"sqlite:///{(Path(temp_dir) / 'empty.db').as_posix()}",
            connect_args={"check_same_thread": False},
        )
        Base.metadata.create_all(bind=test_engine)
        TestSession = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)

        def override_get_db():
            db = TestSession()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        try:
            response = client.get("/api/dashboard")
            assert response.status_code == 200
            assert response.json() == {
                "total_events": 0,
                "drafts": 0,
                "confirmed": 0,
                "upcoming": [],
            }
        finally:
            app.dependency_overrides.pop(get_db, None)
            test_engine.dispose()


def test_dashboard_counts_and_date_filtering():
    from datetime import date, timedelta
    from models import Event

    today = date.today()
    session = main_module.SessionLocal()
    created_ids = []
    try:
        before = client.get("/api/dashboard").json()
        rows = [
            Event(event_name="Dashboard past", event_type="Workshop", venue="Hall",
                  event_date=(today - timedelta(days=2)).isoformat(), start_time="10:00",
                  duration_minutes=60, indoor_outdoor="Indoor", status="Confirmed"),
            Event(event_name="Dashboard today", event_type="Workshop", venue="Hall",
                  event_date=today.isoformat(), start_time="10:00", duration_minutes=60,
                  indoor_outdoor="Indoor", status="Confirmed"),
            Event(event_name="Dashboard future", event_type="Workshop", venue="Hall",
                  event_date=(today + timedelta(days=2)).isoformat(), start_time="10:00",
                  duration_minutes=60, indoor_outdoor="Indoor", status="Confirmed"),
            Event(event_name="Dashboard draft", event_type="Workshop", venue="Hall",
                  event_date=(today + timedelta(days=1)).isoformat(), start_time="10:00",
                  duration_minutes=60, indoor_outdoor="Indoor", status="Draft"),
        ]
        session.add_all(rows)
        session.commit()
        created_ids = [row.id for row in rows]

        result = client.get("/api/dashboard").json()
        assert result["total_events"] == before["total_events"] + 4
        assert result["drafts"] == before["drafts"] + 1
        assert result["confirmed"] == before["confirmed"] + 3
        upcoming_ids = {row["id"] for row in result["upcoming"]}
        assert rows[1].id in upcoming_ids and rows[2].id in upcoming_ids
        assert rows[0].id not in upcoming_ids and rows[3].id not in upcoming_ids
    finally:
        if created_ids:
            session.query(Event).filter(Event.id.in_(created_ids)).delete(synchronize_session=False)
            session.commit()
        session.close()


def test_timetable_supported_image_formats_and_schedule_validation(monkeypatch):
    result = {"days": {day: ["English"] * 7 for day in _timetable_schedule()["days"]}}
    monkeypatch.setattr(main_module, "analyze_timetable_images", lambda *args: json.dumps(result))
    images = [
        ("timetable.jpg", b"\xff\xd8\xffimage", "image/jpeg"),
        ("timetable.png", _valid_image(), "image/png"),
        ("timetable.webp", b"RIFF0000WEBPimage", "image/webp"),
        ("timetable.gif", b"GIF89aimage", "image/gif"),
    ]
    for filename, data, content_type in images:
        response = client.post("/api/timetable/analyze", data=_timetable_form(),
                               files={"images": (filename, data, content_type)})
        assert response.status_code == 200, (content_type, response.text)

    invalid_schedules = []
    missing_day = _timetable_schedule()
    del missing_day["days"]["Saturday"]
    invalid_schedules.append(missing_day)
    bad_clock = _timetable_schedule()
    bad_clock["days"]["Monday"][0].update(start_time="99:00", end_time="10:00")
    invalid_schedules.append(bad_clock)
    reversed_clock = _timetable_schedule()
    reversed_clock["days"]["Monday"][0].update(start_time="10:00", end_time="09:00")
    invalid_schedules.append(reversed_clock)

    for schedule in invalid_schedules:
        form = _timetable_form(schedule=json.dumps(schedule))
        response = client.post("/api/timetable/analyze", data=form,
                               files={"images": ("timetable.png", _valid_image(), "image/png")})
        assert response.status_code == 422
        assert "schedule" in response.json()["detail"]


def test_chat_validation_and_conversation_context(monkeypatch):
    assert client.post("/api/chat", json={"message": "   "}).status_code == 422
    received = []
    monkeypatch.setattr(
        main_module,
        "chat_with_gemini",
        lambda message, history: received.append((message, history)) or "context reply",
    )
    first = client.post("/api/chat", json={"message": "Remember this event"})
    second = client.post("/api/chat", json={"message": "What did I ask you to remember?"})
    assert first.status_code == second.status_code == 200
    assert received[1][0] == "What did I ask you to remember?"
    assert received[1][1][-2:] == [
        {"role": "user", "message": "Remember this event"},
        {"role": "assistant", "message": "context reply"},
    ]


def test_gemini_chat_retries_rate_limits_and_includes_context(monkeypatch):
    from types import SimpleNamespace
    import gemini_service
    from google.genai import errors

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    delays = []
    prompts = []
    client_options = []

    class FakeModels:
        calls = 0

        def generate_content(self, model, contents):
            prompts.append(contents)
            self.calls += 1
            if self.calls == 1:
                raise errors.APIError(429, {"error": "rate limited"})
            return SimpleNamespace(text="Mocked answer")

    models = FakeModels()

    def fake_client(**kwargs):
        client_options.append(kwargs)
        return SimpleNamespace(models=models)

    monkeypatch.setattr(gemini_service.genai, "Client", fake_client)
    monkeypatch.setattr(gemini_service.time, "sleep", delays.append)
    answer = gemini_service.chat_with_gemini(
        "Follow up",
        [{"role": "user", "message": "Previous question"},
         {"role": "assistant", "message": "Previous answer"}],
    )
    assert answer == "Mocked answer"
    assert delays == [1]
    assert client_options[0]["http_options"].timeout == 30_000
    assert "User: Previous question" in prompts[-1]
    assert "Assistant: Previous answer" in prompts[-1]
    assert "User: Follow up" in prompts[-1]


def test_event_plan_fallback_and_update_uses_latest_details(monkeypatch):
    weather_calls = []
    conflict_calls = []
    conflict_result = []
    generated_details = []

    async def unavailable_weather(event_date):
        weather_calls.append(event_date)
        return {"available": False, "message": "Forecast unavailable", "location": "Test"}

    def generate_fallback(event, template, conflicts, weather):
        generated_details.append((event.event_name, event.event_type, event.venue, event.event_date))
        return None

    monkeypatch.setattr(main_module, "get_weather", unavailable_weather)
    monkeypatch.setattr(main_module, "generate_event_plan", generate_fallback)
    monkeypatch.setattr(
        main_module,
        "check_conflicts",
        lambda *args, **kwargs: conflict_calls.append(args[1:]) or list(conflict_result),
    )
    event_id = None
    try:
        conflict_result.append("Overlaps with a scheduled school activity.")
        response = client.post("/api/events", json={
            "event_name": "Plan regression test", "event_type": "Annual Function",
            "venue": "Old Hall", "event_date": "2032-01-05", "start_time": "14:00",
            "duration_minutes": 60, "indoor_outdoor": "Indoor", "action": "save_draft",
        })
        assert response.status_code == 200, response.text
        event_id = response.json()["event"]["id"]
        plan = response.json()["event"]["generated_plan"]
        assert "Annual Function" in plan and "Old Hall" in plan
        assert "Sound system" in plan and "First-aid kit" in plan
        assert "Confirm performances" in plan and "Forecast unavailable" in plan
        assert "Overlaps with a scheduled school activity." in plan

        weather_calls.clear()
        conflict_calls.clear()
        conflict_result.clear()
        updated = client.put(f"/api/events/{event_id}", json={
            "status": "Confirmed", "venue": "New Hall", "event_date": "2032-01-06",
        })
        assert updated.status_code == 200, updated.text
        assert "New Hall" in updated.json()["generated_plan"]
        assert "2032-01-06" in updated.json()["generated_plan"]
        assert "Status:** Confirmed" in updated.json()["generated_plan"]
        assert generated_details[-1] == (
            "Plan regression test", "Annual Function", "New Hall", "2032-01-06",
        )
        assert len(weather_calls) == 1
        assert len(conflict_calls) == 1
    finally:
        if event_id is not None:
            client.delete(f"/api/events/{event_id}")


def test_weather_valid_response_and_outdoor_risk(monkeypatch):
    from datetime import date

    monkeypatch.setenv("WEATHERAPI_KEY", "test-key")

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "location": {"name": "Test City"},
                "forecast": {"forecastday": [{"day": {
                    "condition": {"text": "Heavy rain"},
                    "daily_chance_of_rain": 80,
                    "maxtemp_c": 22,
                    "mintemp_c": 16,
                    "totalprecip_mm": 12.5,
                }}]},
            }

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, params):
            assert params["days"] == 1
            return FakeResponse()

    monkeypatch.setattr(weather_service.httpx, "AsyncClient", FakeClient)
    response = client.get("/api/weather", params={"date": date.today().isoformat()})
    assert response.status_code == 200
    assert response.json()["available"] is True
    assert response.json()["condition"] == "Heavy rain"
    assert main_module.has_weather_risk(response.json()) is True

    monkeypatch.setattr(main_module, "check_conflicts", lambda *args, **kwargs: [])
    confirmation = client.post("/api/events", json={
        "event_name": "Outdoor weather risk test", "event_type": "Workshop",
        "venue": "Grounds", "event_date": date.today().isoformat(),
        "start_time": "16:00", "duration_minutes": 60,
        "indoor_outdoor": "Outdoor", "action": "confirm",
    })
    assert confirmation.status_code == 409
    assert "Weather risk" in confirmation.json()["detail"]["message"]
    assert not any(event["event_name"] == "Outdoor weather risk test"
                   for event in client.get("/api/events").json())


def test_weather_timeout_returns_safe_unavailable_response(monkeypatch):
    from datetime import date
    import httpx

    monkeypatch.setenv("WEATHERAPI_KEY", "test-key")

    class TimeoutClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, *args, **kwargs):
            raise httpx.TimeoutException("timed out")

    monkeypatch.setattr(weather_service.httpx, "AsyncClient", TimeoutClient)
    response = client.get("/api/weather", params={"date": date.today().isoformat()})
    assert response.status_code == 200
    assert response.json()["available"] is False
    assert response.json()["message"] == "Weather lookup failed. Check the WeatherAPI key and connection."


def test_weather_forecast_outside_window_is_unavailable(monkeypatch):
    from datetime import date, timedelta

    monkeypatch.setenv("WEATHERAPI_KEY", "test-key")

    class UnexpectedClient:
        def __init__(self, *args, **kwargs):
            raise AssertionError("No request should be made outside the forecast window")

    monkeypatch.setattr(weather_service.httpx, "AsyncClient", UnexpectedClient)
    forecast_date = (date.today() + timedelta(days=15)).isoformat()
    response = client.get("/api/weather", params={"date": forecast_date})
    assert response.status_code == 200
    assert response.json()["available"] is False
    assert "14 days" in response.json()["message"]


def test_gemini_503_retry_exhaustion(monkeypatch):
    from types import SimpleNamespace
    import pytest
    import gemini_service
    from google.genai import errors

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    delays = []

    class UnavailableModels:
        calls = 0

        def generate_content(self, **kwargs):
            self.calls += 1
            raise errors.ServerError(503, {"error": "unavailable"})

    models = UnavailableModels()
    monkeypatch.setattr(
        gemini_service,
        "_new_gemini_client",
        lambda api_key: SimpleNamespace(models=models),
    )
    monkeypatch.setattr(gemini_service.time, "sleep", delays.append)

    with pytest.raises(errors.ServerError):
        gemini_service.chat_with_gemini("Please retry")

    assert models.calls == 4
    assert delays == [1, 2, 4]


def test_registration_is_pending_and_cannot_login_until_approved():
    from database import SessionLocal
    from models import AdminUser
    response = client.post("/api/auth/register", json={
        "full_name": "Test Staff", "username": "test_staff_approval",
        "password": "Long-Test-Password-2026", "staff_role": "Teaching Staff"
    })
    assert response.status_code == 202, response.text
    db = SessionLocal()
    try:
        user = db.query(AdminUser).filter_by(username="test_staff_approval").first()
        assert user and user.account_status == "pending" and not user.is_active
        pending_id = user.id
    finally:
        db.close()
    denied = client.post("/api/auth/login", json={
        "username": "test_staff_approval", "password": "Long-Test-Password-2026"
    })
    assert denied.status_code == 403
    db = SessionLocal()
    try:
        user = db.query(AdminUser).filter_by(id=pending_id).first()
        user.account_status = "approved"
        user.is_active = True
        db.commit()
    finally:
        db.close()
    accepted = client.post("/api/auth/login", json={
        "username": "test_staff_approval", "password": "Long-Test-Password-2026"
    })
    assert accepted.status_code == 200
    assert accepted.json()["access_token"]
    assert accepted.json()["user"]["username"] == "test_staff_approval"


def test_duplicate_registration_and_weak_password_are_rejected():
    payload = {"full_name": "Duplicate Staff", "username": "duplicate_staff",
               "password": "Strong-Password-123", "staff_role": "Teaching Staff"}
    assert client.post("/api/auth/register", json=payload).status_code == 202
    assert client.post("/api/auth/register", json=payload).status_code == 409
    weak = client.post("/api/auth/register", json={
        "full_name": "Weak Staff", "username": "weak_staff", "password": "short",
        "staff_role": "Teaching Staff"
    })
    assert weak.status_code == 422


def test_only_administrator_can_approve_requests(monkeypatch):
    from database import SessionLocal
    from models import AdminUser
    from auth_service import create_token, hash_password
    db = SessionLocal()
    try:
        admin = AdminUser(full_name="Approval Admin", username="approval_admin",
                          password_hash=hash_password("Admin-Password-2026"), role="admin",
                          is_active=True, account_status="approved")
        db.add(admin); db.commit(); db.refresh(admin)
        admin_id = admin.id
    finally:
        db.close()
    registration = client.post("/api/auth/register", json={
        "full_name": "Approval Test", "username": "approval_test_staff",
        "password": "Staff-Password-2026", "staff_role": "Teaching Staff"
    })
    assert registration.status_code == 202
    monkeypatch.setenv("SSEP_AUTH_REQUIRED", "true")
    assert client.get("/api/admin/account-requests").status_code == 401
    admin_token = create_token(admin_id, "approval_admin", "admin")
    pending = client.get("/api/admin/account-requests", headers={"Authorization": "Bearer " + admin_token})
    assert pending.status_code == 200
    request_row = next(row for row in pending.json() if row["username"] == "approval_test_staff")
    approved = client.post(f"/api/admin/account-requests/{request_row['id']}/approve",
                           headers={"Authorization": "Bearer " + admin_token})
    assert approved.status_code == 200 and approved.json()["status"] == "approved"
    staff_token = create_token(99999, "not-a-user", "staff")
    assert client.get("/api/admin/account-requests", headers={"Authorization": "Bearer " + staff_token}).status_code == 403
    monkeypatch.setenv("SSEP_AUTH_REQUIRED", "false")


def test_favicon_request_does_not_404():
    assert client.get("/favicon.ico").status_code == 204


def test_frontend_registration_is_wired_and_never_uses_get():
    html = (Path(main_module.__file__).resolve().parent.parent / "frontend" / "index.html").read_text(encoding="utf-8")
    assert 'content="/api/auth/register"' in html
    assert "id=\"registerForm\" method=\"post\"" in html and "id=\"lgForm\" method=\"post\"" in html
    assert "rg.form.addEventListener('submit'" in html and "method:'POST'" in html
    assert "/api/admin/account-requests" in html


def test_staff_roles_endpoint_lists_the_four_roles():
    roles = client.get("/api/staff-roles").json()
    assert roles == ["Teaching Staff", "Non-Teaching Staff", "Cadet", "Hostel Superintendent"]


def test_registration_requires_a_valid_staff_role():
    no_role = client.post("/api/auth/register", json={
        "full_name": "No Role Person", "username": "no-role-person", "password": "a-long-enough-password",
    })
    assert no_role.status_code == 422, no_role.text

    bad_role = client.post("/api/auth/register", json={
        "full_name": "Bad Role Person", "username": "bad-role-person", "password": "a-long-enough-password",
        "staff_role": "Principal",
    })
    assert bad_role.status_code == 422, bad_role.text

    good_role = client.post("/api/auth/register", json={
        "full_name": "Good Role Person", "username": "good-role-person", "password": "a-long-enough-password",
        "staff_role": "Cadet",
    })
    assert good_role.status_code == 202, good_role.text


def test_pending_request_shows_the_chosen_role(monkeypatch):
    from auth_service import create_token, hash_password
    from database import SessionLocal
    from models import AdminUser

    db = SessionLocal()
    try:
        admin = AdminUser(full_name="Role Test Admin", username="role-test-admin",
                          password_hash=hash_password("a-long-enough-password"), role="admin",
                          is_active=True, account_status="approved")
        db.add(admin)
        db.commit()
        db.refresh(admin)
        token = create_token(admin.id, admin.username, admin.role)
    finally:
        db.close()

    monkeypatch.setenv("SSEP_AUTH_REQUIRED", "true")
    client.post("/api/auth/register", json={
        "full_name": "Hostel Person", "username": "hostel-person", "password": "a-long-enough-password",
        "staff_role": "Hostel Superintendent",
    })
    headers = {"Authorization": f"Bearer {token}"}
    rows = client.get("/api/admin/account-requests", headers=headers).json()
    match = next((r for r in rows if r["username"] == "hostel-person"), None)
    assert match is not None
    assert set(match) == {"id", "full_name", "username", "staff_role", "account_status"}
    assert match["staff_role"] == "Hostel Superintendent"
    assert match["account_status"] == "pending"
