from sqlalchemy import Column, Integer, String, Text, DateTime, JSON, Boolean
from sqlalchemy.sql import func
from database import Base
class Event(Base):
    __tablename__ = "events"
    id = Column(Integer, primary_key=True, index=True)
    event_name = Column(String(200), nullable=False)
    event_type = Column(String(100), nullable=False)
    venue = Column(String(200), nullable=False)
    event_date = Column(String(10), nullable=False)
    start_time = Column(String(5), nullable=False)
    duration_minutes = Column(Integer, nullable=False)
    indoor_outdoor = Column(String(20), nullable=False, default="Outdoor")
    status = Column(String(20), nullable=False, default="Draft", index=True)
    generated_plan = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
class SchoolSchedule(Base):
    __tablename__ = "school_schedules"
    id = Column(Integer, primary_key=True)
    day_of_week = Column(String(12), nullable=False, index=True)
    start_time = Column(String(5), nullable=False)
    end_time = Column(String(5), nullable=False)
    routine_type = Column(String(100), nullable=False)
    description = Column(String(250), nullable=True)
class EventTemplate(Base):
    __tablename__ = "event_templates"
    id = Column(Integer, primary_key=True)
    event_type = Column(String(100), unique=True, nullable=False)
    default_indoor_outdoor = Column(String(20), nullable=False)
    required_equipment = Column(JSON, nullable=False, default=list)
    required_medical = Column(JSON, nullable=False, default=list)
    preparation_checklist = Column(JSON, nullable=False, default=list)
class ChatMessage(Base):
    __tablename__ = "chat_history"
    id = Column(Integer, primary_key=True)
    role = Column(String(20), nullable=False)
    message = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


# Additional school-administration models from the database handoff.
class AdminUser(Base):
    __tablename__ = "admin_users"

    id = Column(Integer, primary_key=True, index=True)
    full_name = Column(String(150), nullable=False)
    username = Column(String(80), unique=True, nullable=False, index=True)
    password_hash = Column(String(255), nullable=False)
    role = Column(String(40), nullable=False)
    staff_role = Column(String(100), nullable=False, default="Teaching Staff")
    is_active = Column(Boolean, default=False, nullable=False)
    account_status = Column(String(20), nullable=False, default="pending")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
class SchoolInfo(Base):
    __tablename__ = "school_info"

    id = Column(Integer, primary_key=True, index=True)
    school_name = Column(String(200), nullable=False)
    address = Column(Text, nullable=True)
    city = Column(String(100), nullable=True)
    state = Column(String(100), nullable=True)
    phone = Column(String(30), nullable=True)
    email = Column(String(150), nullable=True)
    website = Column(String(200), nullable=True)
    principal_name = Column(String(150), nullable=True)
    established_year = Column(Integer, nullable=True)

# 1. Staff and Administration
class Staff(Base):
    __tablename__ = "staff"

    id = Column(Integer, primary_key=True, index=True)
    full_name = Column(String(150), nullable=False)
    designation = Column(String(100), nullable=False)
    department = Column(String(100), nullable=True)
    phone = Column(String(30), nullable=True)
    email = Column(String(150), nullable=True)
    is_active = Column(Boolean, default=True)


# 2. Classes and Sections
class ClassSection(Base):
    __tablename__ = "class_sections"

    id = Column(Integer, primary_key=True, index=True)
    class_name = Column(String(50), nullable=False)
    section_name = Column(String(30), nullable=True)
    class_teacher = Column(String(150), nullable=True)
    student_strength = Column(Integer, nullable=True)


# 3. Academic Calendar and Holidays
class AcademicCalendar(Base):
    __tablename__ = "academic_calendar"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(200), nullable=False)
    event_type = Column(String(80), nullable=False)
    start_date = Column(String(20), nullable=False)
    end_date = Column(String(20), nullable=True)
    description = Column(Text, nullable=True)


# 4. Event Venues and Facilities
class Venue(Base):
    __tablename__ = "venues"

    id = Column(Integer, primary_key=True, index=True)
    venue_name = Column(String(150), nullable=False)
    location = Column(String(200), nullable=True)
    capacity = Column(Integer, nullable=True)
    facilities = Column(JSON, nullable=True)
    is_available = Column(Boolean, default=True)


# 5. Editable School Timetable
class TimetableEntry(Base):
    __tablename__ = "timetable_entries"

    id = Column(Integer, primary_key=True, index=True)
    class_name = Column(String(50), nullable=False)
    section_name = Column(String(30), nullable=True)
    day_of_week = Column(String(20), nullable=False)
    period_number = Column(Integer, nullable=False)
    start_time = Column(String(10), nullable=False)
    end_time = Column(String(10), nullable=False)
    subject = Column(String(100), nullable=True)
    teacher_name = Column(String(150), nullable=True)
    room = Column(String(50), nullable=True)