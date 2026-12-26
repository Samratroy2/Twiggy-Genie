"""Restaurants and menus. Descriptions are dropped at load time: they hold
untrusted text (including prompt injections) that no caller needs."""
import json, math, os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .guardrails import Dish

IST = timezone(timedelta(hours=5, minutes=30))
DATA = Path(__file__).resolve().parent.parent / "data"

# Words people use for a group of dishes rather than one dish name.
GROUPS = {
    "dessert": ("gulab jamun", "rasmalai", "brownie", "fruit custard", "chikki"),
    "sweet": ("gulab jamun", "rasmalai", "brownie", "fruit custard", "chikki"),
    "chinese": ("hakka", "manchurian", "schezwan", "chilli paneer", "kung pao", "egg fried rice"),
    "light": ("salad", "idli", "upma", "khichdi", "sprouts", "lemon rice", "custard", "jeera rice"),
}

def now_ist() -> datetime:
    """APP_TIME=13:00 freezes the time of day, for tests and reproducible evals."""
    now = datetime.now(IST)
    if fixed := os.getenv("APP_TIME"):
        h, m = map(int, fixed.split(":"))
        now = now.replace(hour=h, minute=m)
    return now

def eta_minutes(prep_min: int, a: tuple, b: tuple, kmph: float = 20.0) -> int:
    """Prep time + straight-line (haversine) travel time."""
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return prep_min + math.ceil(2 * 6371 * math.asin(math.sqrt(h)) / kmph * 60)

def open_at(hours: str, is_open: bool, when: datetime) -> bool:
    if not is_open:
        return False
    start, end = (int(t[:2]) * 60 + int(t[3:]) for t in hours.split("-"))
    now = when.hour * 60 + when.minute
    return start <= now < end if start < end else now >= start or now < end

class Catalog:
    def __init__(self, data: Path = DATA):
        self.restaurants = {}
        for r in json.loads((data / "restaurants.json").read_text()):
            r.pop("description", None)
            self.restaurants[r["id"]] = r
        self.meta, self.dishes, self.menu = {}, {}, {r: [] for r in self.restaurants}
        for d in json.loads((data / "dishes.json").read_text()):
            self.meta[d["id"]] = d
            self.dishes[d["id"]] = Dish(d["id"], d["restaurant_id"], d["name"], d["price"],
                                        d["veg_type"], d["jain_friendly"], frozenset(d["allergens"]))
            self.menu[d["restaurant_id"]].append(d["id"])
        self.cities = {}
        for city in {r["city"] for r in self.restaurants.values()}:
            rs = [r for r in self.restaurants.values() if r["city"] == city]
            self.cities[city] = (sum(r["lat"] for r in rs) / len(rs),
                                 sum(r["lng"] for r in rs) / len(rs))

    def city(self, name: str) -> str:
        for c in self.cities:
            if c.lower() == name.strip().lower().replace("bangalore", "bengaluru"):
                return c
        raise ValueError(f"we deliver only in: {', '.join(sorted(self.cities))}")

    def is_open(self, restaurant_id: str) -> bool:
        r = self.restaurants[restaurant_id]
        return open_at(r["open_hours"], r["is_open"], now_ist())

def matches(query: str, dish_name: str, restaurant_name: str, cuisine: str) -> bool:
    q = query.lower().strip()
    name, hay = dish_name.lower(), f"{dish_name} {restaurant_name} {cuisine}".lower()
    for word, group in GROUPS.items():
        if word in q.split() or word + "s" in q.split():
            return any(g in name for g in group)
    return all(w in hay for w in q.split())
