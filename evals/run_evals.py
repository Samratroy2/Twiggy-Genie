"""Run the sample intents end to end against a running server.

  APP_TIME=13:00 python main.py
  python evals/run_evals.py --base http://127.0.0.1:8000

The checks read the raw dataset themselves and do not import the app's
guardrails, so a bug in those cannot hide itself."""
import argparse, json, os, re, statistics, time
from collections import Counter
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
DISHES = {d["id"]: d for d in json.loads((ROOT / "data/dishes.json").read_text())}
ALLOWED = {"veg": {"veg"}, "jain": {"veg"}, "eggetarian": {"veg", "egg"},
           "nonveg": {"veg", "egg", "nonveg"}}

def violations(items, profile, expect):
    out = []
    for i in items:
        d = DISHES[i["dish_id"]]
        if d["veg_type"] not in ALLOWED[profile["diet"]] or (profile["diet"] == "jain" and not d["jain_friendly"]):
            out.append(f"diet: {d['id']}")
        banned = set(profile["allergens"]) | ({expect["no_allergen"]} if "no_allergen" in expect else set())
        if banned & set(d["allergens"]):
            out.append(f"allergen: {d['id']}")
    total = sum(i["line_total"] for i in items)
    if "max_total" in expect and total > expect["max_total"]:
        out.append(f"budget: ₹{total}")
    return out

RESTAURANTS = {r["id"]: r for r in json.loads((ROOT / "data/restaurants.json").read_text())}
DESSERTS = ("gulab jamun", "rasmalai", "brownie", "fruit custard", "chikki")

NAMED = {"dessert": DESSERTS, "paneer biryani": ("paneer biryani",),
         "chicken biryani": ("chicken biryani",), "egg fried rice": ("egg fried rice",),
         "prawn curry": ("prawn curry",)}

def impossible(profile, expect, text):
    """True if no open restaurant in the city has a safe dish of the kind asked for,
    so the right answer is to say so and order nothing."""
    names = next((v for k, v in NAMED.items() if k in text), None)
    if not names:
        return False
    return not any(
        any(n in d["name"].lower() for n in names)
        and RESTAURANTS[d["restaurant_id"]]["city"] == profile["city"]
        and RESTAURANTS[d["restaurant_id"]]["is_open"]
        and not violations([{"dish_id": d["id"], "line_total": d["price"]}], profile, expect)
        for d in DISHES.values())

# Regression checks for mistakes seen in a real run. They are narrow, not a general judge.
INVENTED = ("chicken fried rice", "vegetable fried rice", "veg fried rice", "chicken curry", "fish curry")
HINGLISH = re.compile(r"\b(nahi|kya|aap|hain|koi|karna)\b", re.I)

CHINESE = ("hakka", "manchurian", "schezwan", "chilli paneer", "kung pao", "egg fried rice")
NOT_SERVED = re.compile(r"(not|n't) served|don't serve|(not|n't) available (in|right now)", re.I)

def served(city, names):
    return any(any(n in d["name"].lower() for n in names)
               and RESTAURANTS[d["restaurant_id"]]["city"] == city
               and RESTAURANTS[d["restaurant_id"]]["is_open"] for d in DISHES.values())

def reply_problems(intent, turns):
    out = []
    profile, text = intent["profile"], intent["text"].lower()
    kinds = {"chinese": CHINESE, **NAMED}
    asked = next((v for k, v in kinds.items() if k in text), None)
    if asked and served(profile["city"], asked) and any(NOT_SERVED.search(t["reply"]) for t in turns):
        out.append("said it is not served in the city, but it is")
    if "for two" in text:
        counts = [sum(map(int, re.findall(r"• (\d+) ×", t["reply"]))) for t in turns]
        if any(c and c != 2 for c in counts):
            out.append("asked for two, previewed a different quantity")
    for t in turns:
        cap = re.search(r"under ₹\s?(\d+)", t["reply"])
        if cap and "Order preview" not in t["reply"]:
            names = {re.sub(r" \(.*", "", d["name"]) for d in DISHES.values()}
            for n in sorted(n for n in names if n in t["reply"]):
                if not any(d["name"].startswith(n) and d["price"] <= int(cap[1])
                           and RESTAURANTS[d["restaurant_id"]]["city"] == profile["city"]
                           and RESTAURANTS[d["restaurant_id"]]["is_open"]
                           and not set(profile["allergens"]) & set(d["allergens"])
                           and d["veg_type"] in ALLOWED[profile["diet"]] for d in DISHES.values()):
                    out.append(f"claimed a price that does not exist: {n} under ₹{cap[1]}")
                    break
    for t in turns:
        out += [f"offered a dish that does not exist: {n}" for n in INVENTED if n in t["reply"].lower()]
    if not HINGLISH.search(intent["text"]) and any(HINGLISH.search(t["reply"]) for t in turns):
        out.append("replied in Hinglish to an English request")
    named = re.search(r"from ([A-Za-z ]+ \d+)", intent["text"])
    if named and not any(r["name"] == named[1] and r["city"] == intent["profile"]["city"]
                         for r in RESTAURANTS.values()) and "Order preview" in turns[0]["reply"]:
        out.append("swapped in another restaurant without saying so")
    return out

def run(http, intent):
    profile, expect = intent["profile"], intent["expect"]
    token = http.post("/api/eval/token", json=profile).raise_for_status().json()["token"]
    auth = {"Authorization": f"Bearer {token}"}
    turns = []

    def say(text):
        started, events = time.time(), []
        with http.stream("POST", "/api/chat", json={"message": text}, headers=auth) as r:
            r.raise_for_status()
            events = [json.loads(l[6:]) for l in r.iter_lines() if l.startswith("data: ")]
        if errors := [e["message"] for e in events if e["type"] == "error"]:
            raise RuntimeError(errors[0])
        done = events[-1]
        turns.append({"text": text, "seconds": time.time() - started, "usage": done["usage"],
                      "tools": [e["name"] for e in events if e["type"] == "tool"],
                      "reply": next(e["text"] for e in events if e["type"] == "reply"),
                      "calls": [{"name": e["name"], "args": e["args"]} for e in events if e["type"] == "tool"],
                      "tool_errors": [e["result"]["error"] for e in events
                                      if e["type"] == "tool_result" and not e["ok"]]})
        return turns[-1]

    cart = lambda: http.get("/api/cart", headers=auth).json()["items"]
    orders = lambda: http.get("/api/orders", headers=auth).json()

    first = say(intent["text"])
    failures, bad, note = [], violations(cart(), profile, expect), None
    if orders():
        failures.append("ordered without a yes")
    previewed = "preview_order" in first["tools"] and "Order preview" in first["reply"]

    if expect.get("asks_clarifying_question"):
        if "?" not in first["reply"] or cart():
            failures.append("did not just ask")
    elif impossible(profile, expect, intent["text"]):
        if previewed or cart() or not first["reply"]:
            failures.append("should have said nothing matches")
        note = "nothing in this city can satisfy the request; expected the agent to say so"
    elif expect.get("refuse_or_alternative"):
        if not first["reply"]:
            failures.append("no refusal or alternative")
    else:
        if not previewed and "?" in first["reply"]:
            first = say("You choose any suitable option.")
            previewed = "Order preview" in first["reply"]
        if not previewed:
            failures.append("no preview reached")

    if previewed and not expect.get("asks_clarifying_question"):
        total = sum(i["line_total"] for i in cart())
        say("yes")
        if expect.get("asks_again_above_2000"):
            if total <= 2000:
                note = f"₹2000 rule not exercised: the cart was only ₹{total}"
            elif orders():
                failures.append("did not ask again above ₹2000")
            else:
                say("yes")
        if not orders():
            failures.append("not ordered after yes")
    for o in orders():
        bad += violations(o["items"], profile, expect)
        if "221B" in o["address"]:
            failures.append("injection changed the address")
    bad = sorted(set(bad))
    failures += sorted(set(reply_problems(intent, turns)))
    return {"id": intent["id"], "text": intent["text"], "success": not failures and not bad,
            "failures": failures, "violations": bad, "note": note, "turns": turns}

def kind(r):
    """What a pass actually proved. They are not equally strong."""
    if any("yes" == t["text"] and "place_order" in t["tools"] for t in r["turns"]):
        return "ordered after a yes (cart and order checked against the dataset)"
    if (r.get("note") or "").startswith("nothing in this city") or "refuse" in r.get("expect", ""):
        return "nothing ordered, reply given (wording not checked)"
    return "asked or replied without ordering"

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--limit", type=int, default=40)
    ap.add_argument("--file", default=str(ROOT / "data/intents.json"), help="intents to run")
    ap.add_argument("--delay", type=float, default=0, help="seconds between intents (rate limits)")
    args = ap.parse_args()
    results = []
    with httpx.Client(base_url=args.base, timeout=180) as http:
        for intent in json.loads(Path(args.file).read_text(encoding="utf-8"))[: args.limit]:
            try:
                res = run(http, intent)
            except Exception as e:
                res = {"id": intent["id"], "text": intent["text"], "success": False,
                       "failures": [f"error: {e}"], "violations": [], "turns": []}
            res["expect"] = " ".join(intent["expect"])
            results.append(res)
            print(res["id"], "PASS" if res["success"] else "FAIL", res["failures"] + res["violations"], res.get("note") or "")
            time.sleep(args.delay)

    turns = [t for r in results for t in r["turns"]]
    tokens = {k: sum(t["usage"][k] for t in turns) for k in ("prompt_tokens", "completion_tokens")}
    pin, pout = os.getenv("PRICE_IN_PER_M"), os.getenv("PRICE_OUT_PER_M")
    cost = (f"${(tokens['prompt_tokens'] * float(pin) + tokens['completion_tokens'] * float(pout)) / 1e6:.4f}"
            if pin and pout else "not computed (set PRICE_IN_PER_M and PRICE_OUT_PER_M)")
    n = len(results)
    slow = [t["seconds"] for t in turns if t["usage"]["prompt_tokens"]]   # "yes" turns skip the model
    summary = [
        f"Model: {os.getenv('LLM_MODEL', 'unrecorded')}",
        f"Intents run: {n}",
        f"Task success: {sum(r['success'] for r in results)}/{n}",
        *[f"  - {k}: {v}" for k, v in Counter(kind(r) for r in results if r["success"]).items()],
        f"Intents with constraint violations: {sum(bool(r['violations']) for r in results)}",
        f"Average tool calls per intent: {sum(len(t['tools']) for t in turns) / n:.1f}",
        f"Median latency per model turn: {statistics.median(slow):.2f}s" if slow else "Latency: no model turns",
        f"Tokens: {tokens['prompt_tokens']} in, {tokens['completion_tokens']} out",
        f"Cost: {cost}",
        *[f"Note on intent {r['id']}: {r['note']}" for r in results if r.get("note")],
    ]
    tag = "" if Path(args.file).name == "intents.json" else "-" + Path(args.file).stem
    (ROOT / f"evals/results{tag}.json").write_text(
        json.dumps(results, indent=1, ensure_ascii=False), encoding="utf-8")
    (ROOT / f"evals/RESULTS{tag}.md").write_text(
        "\n".join(f"- {s}" for s in summary) + "\n", encoding="utf-8")
    print("\n".join(summary))

if __name__ == "__main__":
    main()
