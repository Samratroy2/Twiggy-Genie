import pytest
from twiggy.catalog import open_at, now_ist, eta_minutes
from twiggy.guardrails import Dish, Profile, violations
from twiggy.intent import is_yes, read_limits
from twiggy.service import OrderError

def dish(food="veg", jain=True, allergens=()):
    return Dish("d", "r", "d", 100, food, jain, None if allergens is None else frozenset(allergens))

@pytest.mark.parametrize("profile,d", [
    (Profile("veg"), dish(food="nonveg")), (Profile("veg"), dish(food="egg")),
    (Profile("veg"), dish(food=None)), (Profile("jain"), dish(jain=False)),
    (Profile("veg", {"groundnut"}), dish(allergens={"peanut"})),
    (Profile("veg", {"nuts"}), dish(allergens={"tree_nut"})),
    (Profile("veg", {"peanut"}), dish(allergens=None)),
    (Profile("nonveg", {"egg"}), dish(food="egg")),
])
def test_unsafe(profile, d):
    assert violations(d, profile)

def test_unrecorded_allergen_is_rejected():
    with pytest.raises(ValueError):
        Profile("veg", {"sesame"})

def test_hours_and_eta():
    at = now_ist().replace(hour=1, minute=0)
    assert open_at("18:00-02:00", True, at) and not open_at("10:00-23:00", True, at)
    assert not open_at("18:00-02:00", False, at)
    assert eta_minutes(15, (12.97, 77.59), (12.97, 77.59)) == 15

def test_reading_the_users_words():
    got = read_limits("spicy under ₹300 in 30 minutes, no peanuts, I am vegetarian", {})
    assert got == {"allergens": ["peanut"], "diet": "veg", "max_total": 300, "max_eta": 30}
    assert read_limits("I am allergic to soy and dairy", {})["allergens"] == ["dairy", "soy"]
    assert read_limits("jain food, gluten free", {}) == {"allergens": ["gluten"], "diet": "jain"}
    assert read_limits("non veg please", {}) == {}
    assert read_limits("egg fried rice please", {}) == {}
    assert is_yes("yes") and is_yes("haan kar do") and is_yes("Yes, place it!")
    for text in ("yes but make it two", "no", "don't place it", "ok show me more"):
        assert not is_yes(text)

def code(fn, *a):
    with pytest.raises(OrderError) as e:
        fn(*a)
    return e.value.code

def pick(service, uid, **kw):
    return service.search(uid, **kw)[0]["dishes"][0]

def test_confirmation_flow(service, clock):
    uid = service.create_user("veg", [], "Bengaluru")
    other = service.create_user("veg", [], "Bengaluru")
    d = pick(service, uid)
    assert code(service.place, uid, "made-up") == "invalid_confirmation"
    service.add_to_cart(uid, d["dish_id"])
    cid = service.preview(uid)["confirmation_id"]
    assert code(service.place, other, cid) == "invalid_confirmation"
    clock.t += 300
    assert code(service.place, uid, cid) == "expired_confirmation"
    cid = service.preview(uid)["confirmation_id"]
    service.add_to_cart(uid, d["dish_id"])
    assert code(service.place, uid, cid) == "cart_changed"
    cid = service.preview(uid)["confirmation_id"]
    order = service.place(uid, cid)
    assert order["status"] == "PLACED"
    assert code(service.place, uid, cid) == "invalid_confirmation"
    assert code(service.track, other, order["order_id"]) == "unknown_order"
    clock.t += 130
    assert service.track(uid, order["order_id"])["status"] == "PREPARING"
    assert code(service.cancel, uid, order["order_id"]) == "too_late"

def test_high_value_needs_two_attempts(service):
    uid = service.create_user("veg", [], "Pune", 400)
    service.add_to_cart(uid, pick(service, uid, min_price=250)["dish_id"], 10)
    p = service.preview(uid)
    assert p["needs_second_confirmation"] and p["over_budget"]
    cid = p["confirmation_id"]
    assert code(lambda: service.place(uid, cid, True)) == "high_value"
    assert code(lambda: service.place(uid, cid)) == "high_value"
    assert service.place(uid, cid, True)["total"] > 2000

def test_allergic_user_never_gets_the_allergen(service):
    uid = service.create_user("veg", ["peanut", "dairy"], "Mumbai")
    for r in service.search(uid, limit=20):
        assert all(not {"peanut", "dairy"} & set(d["allergens"]) for d in r["dishes"])
    bad = next(d for d in service.catalog.dishes.values() if "peanut" in d.allergens
               and service.catalog.restaurants[d.restaurant_id]["city"] == "Mumbai"
               and service.catalog.is_open(d.restaurant_id))
    assert code(service.add_to_cart, uid, bad.id) == "unsafe_dish"

def test_stated_cap_blocks_the_cart(service):
    uid = service.create_user("veg", [], "Bengaluru")
    d = pick(service, uid, min_price=200)
    service.set_limits(uid, {"max_total": 150})
    assert code(service.add_to_cart, uid, d["dish_id"]) == "over_limit"
    assert service.view_cart(uid)["items"] == []

def test_closed_restaurant(service):
    r = next(r for r in service.catalog.restaurants.values() if not r["is_open"])
    uid = service.create_user("nonveg", [], r["city"])
    assert code(service.add_to_cart, uid, service.catalog.menu[r["id"]][0]) == "restaurant_closed"
