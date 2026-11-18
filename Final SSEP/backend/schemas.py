from datetime import datetime
from typing import Annotated, Literal, Optional, Union
from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator, ConfigDict

Name200 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Type100 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]

ALLOWED_STAFF_ROLES = [
    "Teaching Staff",
    "Non-Teaching Staff",
    "Cadet",
    "Hostel Superintendent",
]

StaffRoleType = Literal[
    "Teaching Staff",
    "Non-Teaching Staff",
    "Cadet",
    "Hostel Superintendent",
]


def check_date(v):
    if v is None:
        return v
    v = v.strip()
    try:
        parsed = datetime.strptime(v, "%Y-%m-%d")
    except (ValueError, TypeError):
        raise ValueError("Event date must be a real date written as YYYY-MM-DD.")
    if parsed.strftime("%Y-%m-%d") != v or not 2000 <= parsed.year <= 2100:
        raise ValueError("Event date must be a real date written as YYYY-MM-DD, between 2000 and 2100.")
    return v


def check_time(v):
    if v is None:
        return v
    v = v.strip()
    try:
        parsed = datetime.strptime(v, "%H:%M")
    except (ValueError, TypeError):
        raise ValueError("Start time must be a real 24-hour time written as HH:MM.")
    if parsed.strftime("%H:%M") != v:
        raise ValueError("Start time must be a real 24-hour time written as HH:MM.")
    return v


class EventCreate(BaseModel):
    event_name: Name200
    event_type: Type100
    venue: Name200
    event_date: str
    start_time: str
    duration_minutes: int = Field(gt=0, le=1440)
    indoor_outdoor: Literal["Indoor", "Outdoor"] = "Outdoor"
    action: str = "save_draft"

    @field_validator("event_date")
    @classmethod
    def valid_date(cls, v):
        return check_date(v)

    @field_validator("start_time")
    @classmethod
    def valid_time(cls, v):
        return check_time(v)


class EventUpdate(BaseModel):
    event_name: Optional[Name200] = None
    event_type: Optional[Type100] = None
    venue: Optional[Name200] = None
    event_date: Optional[str] = None
    start_time: Optional[str] = None
    duration_minutes: Optional[int] = Field(default=None, gt=0, le=1440)
    indoor_outdoor: Optional[Literal["Indoor", "Outdoor"]] = None
    status: Optional[Literal["Draft", "Confirmed"]] = None

    @field_validator("*")
    @classmethod
    def not_null(cls, v, info):
        if v is None:
            raise ValueError(info.field_name.replace("_", " ").capitalize() + " cannot be empty.")
        return v

    @field_validator("event_date")
    @classmethod
    def valid_date(cls, v):
        return check_date(v)

    @field_validator("start_time")
    @classmethod
    def valid_time(cls, v):
        return check_time(v)


class UserRegisterRequest(BaseModel):
    full_name: str = Field(..., min_length=1)
    username: str = Field(..., min_length=1)
    password: str = Field(..., min_length=1)
    staff_role: StaffRoleType = Field(..., description="The applicant's staff role.")


class AccountRequestResponse(BaseModel):
    id: int
    full_name: str
    username: str
    staff_role: str
    account_status: str

    model_config = ConfigDict(from_attributes=True)


class ChatRequest(BaseModel):
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


TIMETABLE_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")


class TimetablePeriod(BaseModel):
    period: str = Field(min_length=1, max_length=50)
    start_time: Optional[str] = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    end_time: Optional[str] = Field(default=None, pattern=r"^\d{2}:\d{2}$")

    @field_validator("start_time", "end_time")
    @classmethod
    def valid_period_time(cls, value):
        if value is None:
            return value
        try:
            parsed = datetime.strptime(value, "%H:%M")
        except ValueError:
            raise ValueError("Period times must be real 24-hour times written as HH:MM.")
        if parsed.strftime("%H:%M") != value:
            raise ValueError("Period times must be real 24-hour times written as HH:MM.")
        return value

    @model_validator(mode="after")
    def end_after_start(self):
        if self.start_time and self.end_time and self.end_time <= self.start_time:
            raise ValueError("A period end_time must be later than its start_time.")
        return self

    @field_validator("period")
    @classmethod
    def period_name(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("Period cannot be empty.")
        if value.lower() in {"break", "short break", "lunch", "recess"}:
            raise ValueError("Breaks and lunch are not teaching periods.")
        return value


class TimetableSchedule(BaseModel):
    days: dict[str, list[TimetablePeriod]]

    @model_validator(mode="after")
    def validate_days_and_periods(self):
        if set(self.days) != set(TIMETABLE_DAYS):
            raise ValueError("schedule.days must contain exactly Monday through Saturday.")
        if any(len(periods) != 7 for periods in self.days.values()):
            raise ValueError("Every schedule day must contain exactly seven teaching periods.")
        return self


class TimetableEntry(BaseModel):
    subject: str = Field(min_length=1, max_length=200)
    teacher: Optional[str] = Field(default=None, min_length=1, max_length=200)

    @field_validator("subject", "teacher")
    @classmethod
    def clean_text(cls, value):
        if value is None:
            return value
        value = value.strip()
        if not value:
            raise ValueError("Subject and teacher values cannot be empty.")
        return value


TimetableResultEntry = Union[str, TimetableEntry]


class TimetableAnalysisResponse(BaseModel):
    days: dict[str, list[TimetableResultEntry]]
    warnings: list[str] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def validate_result(self):
        if set(self.days) != set(TIMETABLE_DAYS):
            raise ValueError("Analysis must contain exactly Monday through Saturday.")
        if any(len(entries) != 7 for entries in self.days.values()):
            raise ValueError("Analysis must contain exactly seven entries for every day.")
        for entries in self.days.values():
            for entry in entries:
                if isinstance(entry, str) and not entry.strip():
                    raise ValueError("Subject entries cannot be empty.")
        return self