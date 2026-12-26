"""The commerce rules. REST, MCP and Genie all go through this one class."""
import hashlib, json, os, re, secrets, time

from .catalog import Catalog, eta_minutes, matches
from .db import DB
from .guardrails import Profile, norm_allergens, violations

HIGH_VALUE = 2000            # rupees; above this a second confirmation is needed
CONFIRMATION_TTL = 300       # seconds
TOKEN_TTL = 30 * 24 * 3600
STATUSES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
STRICTNESS = ["nonveg", "eggetarian", "veg", "jain"]

class OrderError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message

def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()

def _hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}${key.hex()}"

class Service:
    def __init__(self, db: DB | None = None, catalog: Catalog | None = None, clock=time.time):
        self.db, self.catalog, self.clock = db or DB(), catalog or Catalog(), clock

    # ---- accounts ----
    def create_user(self, diet, allergens, city, budget=500, email=None, password=None, address=None):
        city = self.catalog.city(city)
        p = Profile(diet, frozenset(allergens), budget)
        uid = "usr_" + secrets.token_hex(8)
        lat, lng = self.catalog.cities[city]
        if email and self.db.one("SELECT 1 FROM users WHERE email=?", email.lower()):
            raise OrderError("email_taken", "That email is already registered.")
        self.db.run("INSERT INTO users(id,email,password,diet,allergens,budget,city,address,lat,lng)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)", uid, email.lower() if email else None,
                    _hash_password(password) if password else None, p.diet,
                    json.dumps(sorted(p.allergens)), budget, city,
                    address or f"City centre, {city}", lat, lng)
        return uid

    def login(self, email: str, password: str) -> str:
        u = self.db.one("SELECT id,password FROM users WHERE email=?", email.lower())
        salt = bytes.fromhex(u["password"].split("$")[0]) if u else b"\0" * 16
        given = _hash_password(password, salt)
        if not u or not secrets.compare_digest(given, u["password"]):
            raise OrderError("bad_login", "Wrong email or password.")
        return self.issue_token(u["id"])

    def issue_token(self, user_id: str) -> str:
        token = secrets.token_urlsafe(32)
        self.db.run("INSERT INTO tokens VALUES(?,?,?)", _sha(token), user_id, self.clock() + TOKEN_TTL)
        return token

    def authenticate(self, token: str) -> str | None:
        row = self.db.one("SELECT user_id FROM tokens WHERE hash=? AND expires_at>?",
                          _sha(token), self.clock())
        return row["user_id"] if row else None

    def user(self, user_id: str) -> dict:
        u = dict(self.db.one("SELECT * FROM users WHERE id=?", user_id))
        u.pop("password")
        u["allergens"], u["limits"] = json.loads(u["allergens"]), json.loads(u["limits"])
        return u

    def update_profile(self, user_id, diet, allergens, city, budget, address=None):
        city = self.catalog.city(city)
        p = Profile(diet, frozenset(allergens), budget)
        lat, lng = self.catalog.cities[city]
        self.db.run("UPDATE users SET diet=?,allergens=?,budget=?,city=?,address=?,lat=?,lng=? WHERE id=?",
                    p.diet, json.dumps(sorted(p.allergens)), budget, city,
                    address or f"City centre, {city}", lat, lng, user_id)

    def set_limits(self, user_id: str, limits: dict):
        """Stricter limits for the current chat (e.g. 'no peanuts'). They can only tighten."""
        self.db.run("UPDATE users SET limits=? WHERE id=?", json.dumps(limits), user_id)

    def profile(self, user_id: str) -> Profile:
        u = self.user(user_id)
        lim = u["limits"]
        diet = max(u["diet"], lim.get("diet", u["diet"]), key=STRICTNESS.index)
        return Profile(diet, frozenset(u["allergens"]) | frozenset(lim.get("allergens", [])), u["budget"])

    # ---- browsing ----
    def _eta(self, user: dict, restaurant: dict, prep: int) -> int:
        return eta_minutes(prep, (restaurant["lat"], restaurant["lng"]), (user["lat"], user["lng"]))

    def _dish_view(self, dish_id: str, profile: Profile, user: dict) -> dict:
        d = self.catalog.meta[dish_id]
        bad = violations(self.catalog.dishes[dish_id], profile)
        r = self.catalog.restaurants[d["restaurant_id"]]
        return {**{k: d[k] for k in ("name", "veg_type", "jain_friendly", "spice_level", "allergens",
                                     "price", "rating", "prep_minutes")},
                "dish_id": dish_id, "eta_minutes": self._eta(user, r, d["prep_minutes"]),
                "allowed": not bad, "blocked_reasons": bad}

    def search(self, user_id, query=None, cuisine=None, veg_only=False, max_price=None,
               min_price=None, min_rating=None, max_eta_minutes=None, min_spice=None,
               max_spice=None, exclude_allergens=(), limit=5) -> list[dict]:
        """Open restaurants in the user's city, listing only dishes safe for them."""
        user, profile = self.user(user_id), self.profile(user_id)
        extra = {x for a in exclude_allergens for x in norm_allergens(a)}
        out = []
        for rid, r in self.catalog.restaurants.items():
            if r["city"] != user["city"] or not self.catalog.is_open(rid):
                continue
            if cuisine and cuisine.lower() != r["cuisine"].lower():
                continue
            if min_rating and r["rating"] < min_rating:
                continue
            found = []
            for did in self.catalog.menu[rid]:
                d = self.catalog.meta[did]
                if ((query and not matches(query, d["name"], r["name"], r["cuisine"]))
                        or (veg_only and d["veg_type"] != "veg")
                        or (max_price is not None and d["price"] > max_price)
                        or (min_price is not None and d["price"] < min_price)
                        or (min_spice is not None and d["spice_level"] < min_spice)
                        or (max_spice is not None and d["spice_level"] > max_spice)
                        or extra & set(d["allergens"])):
                    continue
                view = self._dish_view(did, profile, user)
                if view["allowed"] and (max_eta_minutes is None or view["eta_minutes"] <= max_eta_minutes):
                    found.append(view)
            if found:
                found.sort(key=lambda v: (-v["rating"], v["price"]))
                out.append({"restaurant_id": rid, "name": r["name"], "cuisine": r["cuisine"],
                            "rating": r["rating"], "price_band": r["price_band"],
                            "eta_minutes": min(v["eta_minutes"] for v in found),
                            "dishes": found[:4]})
        out.sort(key=lambda x: (-x["rating"], x["eta_minutes"]))
        return out[:max(1, min(limit, 20))]

    def city_dishes(self, user_id: str) -> tuple[list[str], list[str]]:
        """(what this user can get now, with the lowest price; what is served but blocked for them).
        Keeping the two apart stops 'not safe for you' being reported as 'not served'."""
        user, profile = self.user(user_id), self.profile(user_id)
        cap = user["limits"].get("max_total")
        cheapest, served = {}, set()
        for rid, r in self.catalog.restaurants.items():
            if r["city"] == user["city"] and self.catalog.is_open(rid):
                for did in self.catalog.menu[rid]:
                    dish = self.catalog.dishes[did]
                    name = re.sub(r" \((Combo|Large|Regular|Special)\)$", "", dish.name)
                    served.add(name)
                    if not violations(dish, profile) and not (cap and dish.price > cap):
                        cheapest[name] = min(dish.price, cheapest.get(name, dish.price))
        can = [f"{n} (from ₹{p})" for n, p in sorted(cheapest.items())]
        return can, sorted(served - set(cheapest))

    def missing_restaurant(self, user_id: str, text: str) -> str | None:
        """A restaurant the user named ('from Spice House 7') that isn't in their city."""
        m = re.search(r"\bfrom\s+([A-Za-z]+(?:\s+[A-Za-z]+){0,2}\s+\d{1,3})\b", text, re.I)
        if not m:
            return None
        city = self.user(user_id)["city"]
        here = [r["name"].lower() for r in self.catalog.restaurants.values() if r["city"] == city]
        return None if any(m[1].lower().endswith(n) for n in here) else m[1]

    def menu(self, user_id: str, restaurant_id: str, include_blocked=True) -> dict:
        r = self.catalog.restaurants.get(restaurant_id)
        if not r:
            raise OrderError("unknown_restaurant", "No such restaurant.")
        user, profile = self.user(user_id), self.profile(user_id)
        dishes = [self._dish_view(d, profile, user) for d in self.catalog.menu[restaurant_id]]
        return {"restaurant_id": restaurant_id, "name": r["name"], "city": r["city"],
                "is_open": self.catalog.is_open(restaurant_id), "open_hours": r["open_hours"],
                "delivers_to_you": r["city"] == user["city"],
                "dishes": [d for d in dishes if include_blocked or d["allowed"]]}

    # ---- cart ----
    def _check(self, user: dict, profile: Profile, dish_id: str):
        dish = self.catalog.dishes.get(dish_id)
        if dish is None:
            raise OrderError("unknown_dish", "No such dish.")
        r = self.catalog.restaurants[dish.restaurant_id]
        if r["city"] != user["city"]:
            raise OrderError("out_of_area", f"{r['name']} does not deliver to {user['city']}.")
        if not self.catalog.is_open(dish.restaurant_id):
            raise OrderError("restaurant_closed", f"{r['name']} is closed.")
        if bad := violations(dish, profile):
            raise OrderError("unsafe_dish", f"{dish.name} ({dish_id}): " + "; ".join(bad))
        return dish

    def _cart_rows(self, user_id: str) -> list[tuple]:
        return [(r["dish_id"], r["qty"]) for r in self.db.all(
            "SELECT dish_id,qty FROM cart_items WHERE user_id=? ORDER BY dish_id", user_id)]

    def view_cart(self, user_id: str) -> dict:
        items, rid = [], None
        for did, qty in self._cart_rows(user_id):
            d = self.catalog.dishes[did]
            rid = d.restaurant_id
            items.append({"dish_id": did, "name": d.name, "quantity": qty, "price": d.price,
                          "line_total": qty * d.price})
        return {"restaurant_id": rid,
                "restaurant_name": self.catalog.restaurants[rid]["name"] if rid else None,
                "items": items, "total": sum(i["line_total"] for i in items)}

    def add_to_cart(self, user_id, dish_id, quantity=1, mode="add", replace_cart=False) -> dict:
        with self.db.lock:
            have = dict(self._cart_rows(user_id))
            qty = quantity + (have.get(dish_id, 0) if mode == "add" else 0)
            if quantity < 0 or qty > 50 or (mode == "add" and quantity == 0):
                raise OrderError("bad_quantity", "Cart quantities must be 1 to 50.")
            if qty == 0:
                self.db.run("DELETE FROM cart_items WHERE user_id=? AND dish_id=?", user_id, dish_id)
                return self.view_cart(user_id)
            dish = self._check(self.user(user_id), self.profile(user_id), dish_id)
            others = {self.catalog.dishes[d].restaurant_id for d in have}
            if others - {dish.restaurant_id}:
                if not replace_cart:
                    raise OrderError("other_restaurant", "The cart has items from another restaurant. "
                                     "Ask the user, then pass replace_cart=true.")
                have = {}
            cap = self.user(user_id)["limits"].get("max_total")
            total = dish.price * qty + sum(self.catalog.dishes[d].price * n
                                           for d, n in have.items() if d != dish_id)
            if cap and total > cap:
                raise OrderError("over_limit", f"That makes ₹{total}, above the ₹{cap} the user asked for.")
            if others - {dish.restaurant_id}:
                self.db.run("DELETE FROM cart_items WHERE user_id=?", user_id)
            self.db.run("INSERT INTO cart_items VALUES(?,?,?) ON CONFLICT(user_id,dish_id) "
                        "DO UPDATE SET qty=excluded.qty", user_id, dish_id, qty)
            return self.view_cart(user_id)

    # ---- preview and place ----
    def _price(self, user_id: str):
        rows = self._cart_rows(user_id)
        if not rows:
            raise OrderError("empty_cart", "The cart is empty.")
        user, profile = self.user(user_id), self.profile(user_id)
        for did, _ in rows:
            self._check(user, profile, did)
        cart = self.view_cart(user_id)
        prep = max(self.catalog.meta[d]["prep_minutes"] for d, _ in rows)
        eta = self._eta(user, self.catalog.restaurants[cart["restaurant_id"]], prep)
        lim = user["limits"]
        if (cap := lim.get("max_total")) and cart["total"] > cap:
            raise OrderError("over_limit", f"Total ₹{cart['total']} is above the ₹{cap} the user asked for.")
        if (cap := lim.get("max_eta")) and eta > cap:
            raise OrderError("too_slow", f"ETA {eta} min is above the {cap} min the user asked for.")
        blob = json.dumps([cart["items"], user["address"], user["city"], profile.diet,
                           sorted(profile.allergens)], sort_keys=True)
        return cart, user, profile, eta, _sha(blob)

    def preview(self, user_id: str) -> dict:
        with self.db.lock:
            cart, user, profile, eta, fp = self._price(user_id)
            cid = "cnf_" + secrets.token_urlsafe(16)
            self.db.run("DELETE FROM confirmations WHERE user_id=?", user_id)   # one live preview
            self.db.run("INSERT INTO confirmations(id,user_id,fingerprint,expires_at) VALUES(?,?,?,?)",
                        cid, user_id, fp, self.clock() + CONFIRMATION_TTL)
            return {**cart, "confirmation_id": cid, "address": user["address"], "eta_minutes": eta,
                    "budget": profile.budget, "over_budget": cart["total"] > profile.budget,
                    "needs_second_confirmation": cart["total"] > HIGH_VALUE,
                    "expires_in_seconds": CONFIRMATION_TTL}

    def place(self, user_id: str, confirmation_id: str, confirm_high_value=False) -> dict:
        with self.db.lock:
            conf = self.db.one("SELECT * FROM confirmations WHERE id=? AND user_id=?",
                               confirmation_id, user_id)
            if conf is None:
                raise OrderError("invalid_confirmation", "Unknown or used confirmation id. Preview first.")
            drop = "DELETE FROM confirmations WHERE id=?"
            if self.clock() >= conf["expires_at"]:
                self.db.run(drop, confirmation_id)
                raise OrderError("expired_confirmation", "The preview expired. Preview again.")
            cart, user, _, eta, fp = self._price(user_id)
            if fp != conf["fingerprint"]:
                self.db.run(drop, confirmation_id)
                raise OrderError("cart_changed", "Cart, address or profile changed. Preview again.")
            if cart["total"] > HIGH_VALUE:
                # The first attempt never orders, even if the flag is already set.
                if not conf["high_value_acked"]:
                    self.db.run("UPDATE confirmations SET high_value_acked=1 WHERE id=?", confirmation_id)
                    raise OrderError("high_value", f"Total ₹{cart['total']} is above ₹{HIGH_VALUE}. Ask "
                                     "the user again, then retry with confirm_high_value=true.")
                if not confirm_high_value:
                    raise OrderError("high_value", "A second confirmation is required.")
            order_id = "ord_" + secrets.token_hex(8)
            self.db.run(drop, confirmation_id)                                   # single use
            self.db.run("INSERT INTO orders(id,user_id,restaurant_id,lines,total,address,eta_minutes,"
                        "placed_at) VALUES(?,?,?,?,?,?,?,?)", order_id, user_id, cart["restaurant_id"],
                        json.dumps(cart["items"]), cart["total"], user["address"], eta, self.clock())
            self.db.run("DELETE FROM cart_items WHERE user_id=?", user_id)
            return self.track(user_id, order_id)

    # ---- lifecycle ----
    def _order(self, user_id: str, order_id: str):
        o = self.db.one("SELECT * FROM orders WHERE id=? AND user_id=?", order_id, user_id)
        if o is None:
            raise OrderError("unknown_order", "No such order.")
        return o

    def track(self, user_id: str, order_id: str) -> dict:
        """The simulator: status follows elapsed time, so it survives restarts."""
        o = self._order(user_id, order_id)
        step = float(os.getenv("ORDER_STEP_SECONDS", "60"))
        i = min(int((self.clock() - o["placed_at"]) / step), len(STATUSES) - 1)
        return {"order_id": order_id, "status": "CANCELLED" if o["cancelled"] else STATUSES[i],
                "restaurant_name": self.catalog.restaurants[o["restaurant_id"]]["name"],
                "items": json.loads(o["lines"]), "total": o["total"], "address": o["address"],
                "eta_minutes": o["eta_minutes"]}

    def cancel(self, user_id: str, order_id: str) -> dict:
        with self.db.lock:
            if self.track(user_id, order_id)["status"] not in ("PLACED", "ACCEPTED"):
                raise OrderError("too_late", "Only PLACED or ACCEPTED orders can be cancelled.")
            self.db.run("UPDATE orders SET cancelled=1 WHERE id=?", order_id)
            return self.track(user_id, order_id)

    def history(self, user_id: str, limit=5) -> list[dict]:
        rows = self.db.all("SELECT id FROM orders WHERE user_id=? AND cancelled=0 "
                           "ORDER BY placed_at DESC LIMIT ?", user_id, limit)
        return [self.track(user_id, r["id"]) for r in rows]
