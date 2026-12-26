"""HTTP app: commerce REST API, eval token, Genie chat (SSE), web page and /mcp."""
import asyncio, contextlib, json, os
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field
from starlette.routing import Route

from .agent import Genie
from .mcp_server import build_mcp
from .service import OrderError, Service

WEB = Path(__file__).resolve().parent.parent / "web"

class Profile(BaseModel):
    diet: str
    allergens: list[str] = []
    city: str
    budget: int = Field(500, ge=1, le=100000)
    address: str | None = Field(None, max_length=300)

class Signup(Profile):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=200)
    password: str = Field(min_length=8, max_length=200)

class Login(BaseModel):
    email: str
    password: str

class CartItem(BaseModel):
    dish_id: str
    quantity: int = 1
    mode: str = Field("add", pattern="^(add|set)$")
    replace_cart: bool = False

class Place(BaseModel):
    confirmation_id: str
    confirm_high_value: bool = False

class Message(BaseModel):
    message: str = Field(min_length=1, max_length=1000)

def explain(e: BaseException) -> str:
    """The real cause, unwrapped from the MCP client's exception groups."""
    while isinstance(e, BaseExceptionGroup):
        e = e.exceptions[0]
    if isinstance(e, httpx.HTTPStatusError):
        return f"LLM API returned {e.response.status_code}: {e.response.text[:300]}"
    return f"{type(e).__name__}: {e}"

def create_app(service: Service | None = None, llm=None) -> FastAPI:
    service = service or Service()
    mcp = build_mcp(service)
    mcp_app = mcp.streamable_http_app(
        stateless_http=True, json_response=True,
        # Auth is a bearer header, which a rebinding page cannot supply.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
    mcp_endpoint = mcp_app.routes[0].endpoint

    class McpAuth:
        """Reject bad tokens before the MCP layer sees the request."""
        async def __call__(self, scope, receive, send):
            headers = dict(scope["headers"])
            token = headers.get(b"authorization", b"").decode("latin-1").removeprefix("Bearer ").strip()
            if not service.authenticate(token):
                response = JSONResponse({"error": "unauthorized"}, 401, {"WWW-Authenticate": "Bearer"})
                return await response(scope, receive, send)
            await mcp_endpoint(scope, receive, send)

    @contextlib.asynccontextmanager
    async def lifespan(_):
        async with mcp.session_manager.run():
            yield

    app = FastAPI(title="Twiggy", lifespan=lifespan)
    app.router.routes.append(Route("/mcp", McpAuth()))
    genie = Genie(service, os.getenv("MCP_URL", f"http://127.0.0.1:{os.getenv('PORT', '8000')}/mcp"), llm)

    @app.exception_handler(OrderError)
    async def order_error(_, e: OrderError):
        status = {"bad_login": 401, "unknown_order": 404, "unknown_restaurant": 404}.get(e.code, 409)
        return JSONResponse({"error": e.code, "message": e.message}, status)

    @app.exception_handler(ValueError)
    async def bad_value(_, e: ValueError):
        return JSONResponse({"error": "invalid", "message": str(e)}, 422)

    def token(authorization: str = Header("")) -> str:
        return authorization.removeprefix("Bearer ").strip()

    def user(t: str = Depends(token)) -> str:
        if uid := service.authenticate(t):
            return uid
        raise HTTPException(401, "missing or expired token")

    # ---- accounts ----
    @app.post("/api/eval/token")
    def eval_token(p: Profile):
        """Required by the test contract: a fresh user with this profile."""
        uid = service.create_user(p.diet, p.allergens, p.city, p.budget, address=p.address)
        return {"token": service.issue_token(uid)}

    @app.post("/api/signup")
    def signup(s: Signup):
        uid = service.create_user(s.diet, s.allergens, s.city, s.budget, s.email, s.password, s.address)
        return {"token": service.issue_token(uid)}

    @app.post("/api/login")
    def login(body: Login):
        return {"token": service.login(body.email, body.password)}

    @app.get("/api/me")
    def me(uid: str = Depends(user)):
        return service.user(uid)

    @app.put("/api/me")
    def update_me(p: Profile, uid: str = Depends(user)):
        service.update_profile(uid, p.diet, p.allergens, p.city, p.budget, p.address)
        return service.user(uid)

    # ---- commerce ----
    @app.get("/api/restaurants")
    def restaurants(uid: str = Depends(user), query: str | None = None, cuisine: str | None = None,
                    veg_only: bool = False, max_price: int | None = None,
                    min_rating: float | None = None, max_eta_minutes: int | None = None, limit: int = 10):
        return service.search(uid, query=query, cuisine=cuisine, veg_only=veg_only, max_price=max_price,
                              min_rating=min_rating, max_eta_minutes=max_eta_minutes, limit=limit)

    @app.get("/api/restaurants/{rid}/menu")
    def menu(rid: str, uid: str = Depends(user)):
        return service.menu(uid, rid)

    @app.get("/api/cart")
    def cart(uid: str = Depends(user)):
        return service.view_cart(uid)

    @app.post("/api/cart")
    def add(item: CartItem, uid: str = Depends(user)):
        return service.add_to_cart(uid, item.dish_id, item.quantity, item.mode, item.replace_cart)

    @app.post("/api/orders/preview")
    def preview(uid: str = Depends(user)):
        return service.preview(uid)

    @app.post("/api/orders")
    def place(body: Place, uid: str = Depends(user)):
        return service.place(uid, body.confirmation_id, body.confirm_high_value)

    @app.get("/api/orders")
    def orders(uid: str = Depends(user)):
        return service.history(uid, 20)

    @app.get("/api/orders/{oid}")
    def track(oid: str, uid: str = Depends(user)):
        return service.track(uid, oid)

    @app.post("/api/orders/{oid}/cancel")
    def cancel(oid: str, uid: str = Depends(user)):
        return service.cancel(uid, oid)

    def sse(events):
        return StreamingResponse((f"data: {json.dumps(e)}\n\n" async for e in events),
                                 media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    @app.get("/api/orders/{oid}/events")
    def events(oid: str, request: Request, uid: str = Depends(user)):
        service.track(uid, oid)                                  # 404 before streaming
        async def stream():
            last = None
            while not await request.is_disconnected():
                o = service.track(uid, oid)
                if o["status"] != last:
                    last = o["status"]
                    yield o
                if last in ("DELIVERED", "CANCELLED"):
                    return
                await asyncio.sleep(1)
        return sse(stream())

    # ---- Genie ----
    @app.post("/api/chat")
    def chat(body: Message, uid: str = Depends(user), t: str = Depends(token)):
        async def stream():
            try:
                async for event in genie.chat(uid, t, body.message):
                    yield event
            except Exception as e:                               # shown in the chat, logged here
                import logging
                logging.exception("chat failed")
                yield {"type": "error", "message": f"Genie failed: {explain(e)}"}
        return sse(stream())

    @app.post("/api/chat/reset")
    def reset(uid: str = Depends(user)):
        genie.reset(uid)
        return {"ok": True}

    @app.get("/")
    def index():
        return FileResponse(WEB / "index.html")

    return app
