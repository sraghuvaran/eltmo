"""Open-Meteo weather API.

Daily weather for the city of each store, from the free Open-Meteo historical weather API
(no key needed). Loaded incrementally: each run fetches only the days after the last one
loaded. Analysts join it to store sales to see how rain and heat move foot traffic.

Eltmo runs this file with the destination of the environment it runs in, so it names
no destination. Run it locally with, for example:
    DESTINATION_TYPE=duckdb DESTINATION__DUCKDB__CREDENTIALS=../retail_demo.duckdb python store_weather.py
"""
import os
from datetime import date, timedelta

import dlt
from dlt.sources.helpers import requests

API = os.environ.get("OPEN_METEO_URL", "https://archive-api.open-meteo.com/v1/archive")
DAILY = ["temperature_2m_max", "temperature_2m_min", "precipitation_sum", "snowfall_sum", "wind_speed_10m_max"]
# The cities of the stores in seeds/raw_stores.csv
CITIES = {
    "Austin": (30.27, -97.74), "Denver": (39.74, -104.99), "Seattle": (47.61, -122.33),
    "Chicago": (41.88, -87.63), "Boston": (42.36, -71.06), "Portland": (45.52, -122.68),
    "Toronto": (43.65, -79.38), "Vancouver": (49.28, -123.12),
}


@dlt.resource(name="daily_weather", primary_key=("city", "date"), write_disposition="merge",
              columns={"date": {"data_type": "date"}})
def daily_weather(day=dlt.sources.incremental("date", initial_value="2025-01-01")):
    start = day.last_value if isinstance(day.last_value, date) else date.fromisoformat(day.last_value)
    end = date.today() - timedelta(days=3)  # the archive lags a few days behind
    if start > end:
        return
    for city, (lat, lon) in CITIES.items():
        res = requests.get(API, params={
            "latitude": lat, "longitude": lon, "start_date": start.isoformat(), "end_date": end.isoformat(),
            "daily": ",".join(DAILY), "timezone": "UTC",
        })
        res.raise_for_status()
        data = res.json()["daily"]
        yield [{"city": city, "date": d, **{k: data[k][i] for k in DAILY}} for i, d in enumerate(data["time"])]


if __name__ == "__main__":
    pipeline = dlt.pipeline(pipeline_name="store_weather", dataset_name="raw_weather", progress="log")
    print(pipeline.run(daily_weather()))
