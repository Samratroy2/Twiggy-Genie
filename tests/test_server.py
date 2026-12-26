"""End to end over HTTP: MCP client -> /mcp, and Genie with a scripted model."""
import asyncio, json
import httpx, httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

def token(base, **profile):
    body = {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500, **profile}
    return httpx.post(f"{base}/api/eval/token", json=body).json()["token"]

def chat(base, t, text):
    r = httpx.post(f"{base}/api/chat", json={"message": text},
                   headers={"Authorization": f"Bearer {t}"}, timeout=30)
    return [json.loads(l[6:]) for l in r.text.splitlines() if l.startswith("data: ")]

def reply(events):
    return next((e["text"] for e in events if e["type"] == "reply"), events)

def test_mcp(live):
    base, _, _ = live
    assert httpx.post(f"{base}/mcp", json={}).status_code == 401

    async def go():
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token(base)}"}) as h:
            async with Client(streamable_http_client(f"{base}/mcp", http_client=h)) as mcp:
                tools = {t.name: t for t in (await mcp.list_tools()).tools}
                assert {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order",
                        "place_order", "track_order", "cancel_order"} <= set(tools)
                assert all(t.output_schema for t in tools.values())
                found = (await mcp.call_tool("search_restaurants", {})).structured_content
                assert "description" not in json.dumps(found)
                dish = found["restaurants"][0]["dishes"][0]["dish_id"]
                await mcp.call_tool("add_to_cart", {"dish_id": dish})
                assert (await mcp.call_tool("place_order", {"confirmation_id": "nope"})).is_error
                p = (await mcp.call_tool("preview_order", {})).structured_content
                o = await mcp.call_tool("place_order", {"confirmation_id": p["confirmation_id"]})
                assert not o.is_error and o.structured_content["status"] == "PLACED"
    asyncio.run(go())

def test_genie_orders_only_after_yes(live):
    base, llm, service = live
    t = token(base)
    uid = service.authenticate(t)
    dish = service.search(uid)[0]["dishes"][0]["dish_id"]
    llm.script = [[("add_to_cart", json.dumps({"dish_id": dish})), ("preview_order", "{}"),
                   ("place_order", '{"confirmation_id":"x"}')], "Placed!"]
    events = chat(base, t, "get me lunch")
    assert "Order preview" in reply(events), events
    assert "place_order" not in llm.seen_tools
    assert service.history(uid) == []
    assert "Order placed" in reply(chat(base, t, "yes"))
    assert len(service.history(uid)) == 1

def test_genie_empty_cart_edit_asks(live):
    base, _, _ = live
    assert "?" in reply(chat(base, token(base), "make it two"))

def test_llm_failure_names_the_cause(live):
    base, llm, _ = live

    async def broken(messages, tools):
        raise RuntimeError("Set LLM_BASE_URL, LLM_API_KEY and LLM_MODEL.")
    FakeCall = type(llm).__call__
    type(llm).__call__ = lambda self, m, t: broken(m, t)
    try:
        events = chat(base, token(base), "get me lunch")
    finally:
        type(llm).__call__ = FakeCall
    assert "LLM_API_KEY" in events[-1]["message"], events

def test_genie_does_not_swap_a_missing_restaurant(live):
    base, _, _ = live
    text = reply(chat(base, token(base), "order from Spice House 7, whatever they recommend"))
    assert "couldn't find Spice House 7" in text

def test_dish_list_only_has_what_the_user_can_get(live):
    _, _, service = live
    uid = service.create_user("nonveg", ["shellfish"], "Mumbai")
    can, blocked = service.city_dishes(uid)
    assert "Prawn Curry" in blocked                              # served, but unsafe for them
    assert any("Chicken Biryani" in n for n in can)
    service.set_limits(uid, {"max_total": 1})
    assert service.city_dishes(uid)[0] == []
