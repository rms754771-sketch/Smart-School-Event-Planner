from datetime import datetime, timedelta
from models import SchoolSchedule, Event
def overlaps(a,b,c,d): return a<d and c<b
def check_conflicts(db,event_date,start_time,duration_minutes,exclude_event_id=None):
    start=datetime.strptime(f"{event_date} {start_time}","%Y-%m-%d %H:%M")
    end=start+timedelta(minutes=duration_minutes); day=start.strftime("%A"); alerts=[]
    for r in db.query(SchoolSchedule).filter(SchoolSchedule.day_of_week==day).all():
        a=datetime.strptime(f"{event_date} {r.start_time}","%Y-%m-%d %H:%M")
        b=datetime.strptime(f"{event_date} {r.end_time}","%Y-%m-%d %H:%M")
        if overlaps(start,end,a,b): alerts.append(f"Overlaps with {r.routine_type} ({r.start_time}–{r.end_time}).")
    for e in db.query(Event).filter(Event.event_date==event_date,Event.status=="Confirmed").all():
        if exclude_event_id is not None and e.id==exclude_event_id: continue
        a=datetime.strptime(f"{e.event_date} {e.start_time}","%Y-%m-%d %H:%M")
        b=a+timedelta(minutes=e.duration_minutes)
        if overlaps(start,end,a,b): alerts.append(f"Overlaps with confirmed event: {e.event_name} ({e.start_time}, {e.duration_minutes} min).")
    return alerts
