import os, socket, threading, time
import pytest, uvicorn

os.environ["APP_TIME"] = "13:00"

from twiggy.app import create_app
from twiggy.db import DB
from twiggy.service import Service

class Clock:
    t = 1_000_000.0
    def __call__(self):
        return self.t

@pytest.fixture
def clock():
    return Clock()

@pytest.fixture
def service(clock):
    return Service(DB(":memory:"), clock=clock)

class FakeLLM:
    """A script of model turns: each is a list of (tool, args) or a final string."""
    def __init__(self):
        self.script, self.seen_tools = [], []

    async def __call__(self, messages, tools):
        self.seen_tools = [t["function"]["name"] for t in tools]
        step = self.script.pop(0)
        if isinstance(step, str):
            return {"role": "assistant", "content": step}, {}
        return {"role": "assistant", "content": None, "tool_calls": [
            {"id": f"c{i}", "type": "function", "function": {"name": n, "arguments": a}}
            for i, (n, a) in enumerate(step)]}, {}

@pytest.fixture
def live(service, monkeypatch):
    """A real server on a free port, so MCP runs over Streamable HTTP."""
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    monkeypatch.setenv("MCP_URL", f"http://127.0.0.1:{port}/mcp")
    llm = FakeLLM()
    server = uvicorn.Server(uvicorn.Config(create_app(service, llm), port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}", llm, service
    server.should_exit = True
    thread.join(5)
