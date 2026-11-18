import os, httpx
import logging
logger=logging.getLogger(__name__)
from datetime import date
async def get_weather(event_date, location=None):
    key=os.getenv("WEATHERAPI_KEY"); location=location or os.getenv("SCHOOL_LOCATION","Bengaluru, Karnataka")
    if not key: return {"available":False,"message":"WeatherAPI key not configured.","location":location}
    try:
        target=date.fromisoformat(event_date); ahead=(target-date.today()).days
        if ahead<0 or ahead>14: return {"available":False,"message":"Forecast is typically available up to 14 days ahead.","location":location}
        async with httpx.AsyncClient(timeout=12) as c:
            r=await c.get("https://api.weatherapi.com/v1/forecast.json",params={"key":key,"q":location,"days":max(1,ahead+1),"aqi":"no","alerts":"yes"})
            r.raise_for_status(); data=r.json()
        day=data["forecast"]["forecastday"][-1]["day"]
        return {"available":True,"location":data["location"]["name"],"date":event_date,
          "condition":day["condition"]["text"],"chance_of_rain":day.get("daily_chance_of_rain",0),
          "max_temp_c":day.get("maxtemp_c"),"min_temp_c":day.get("mintemp_c"),"total_precip_mm":day.get("totalprecip_mm")}
    except Exception as e:
        logger.warning("Weather lookup failed: %s", type(e).__name__)
        return {"available":False,"message":"Weather lookup failed. Check the WeatherAPI key and connection.","location":location}
