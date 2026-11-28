from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING, Annotated, Any

import httpx2
import pytest
from httpx2.websockets import ASGIWebSocketTransport, WebSocketDisconnect
from pydantic import BaseModel, ValidationError

from httpxic import APIClient, Body, ClientT, Header, Query
from httpxic.websockets import AsyncWebSocket, WebSocket, websocket

if TYPE_CHECKING:
    from collections.abc import Generator


class Outgoing(BaseModel):
    text: str


class Incoming(BaseModel):
    text: str
    shout: bool = False


class ChatClient(APIClient[ClientT]):
    @websocket("/rooms/{room}", subprotocols=["chat.v1"], headers={"X-App": "demo"})
    def join(
        self,
        room: str,
        ticket: Annotated[str, Query()],
        trace: Annotated[str, Header(alias="X-Trace")] = "t0",
    ) -> WebSocket[Outgoing, Incoming]: ...


def make_app(scopes: list[dict[str, Any]]) -> Any:
    async def app(scope: Any, receive: Any, send: Any) -> None:
        scopes.append(scope)
        await receive()
        await send({"type": "websocket.accept", "subprotocol": "chat.v1"})
        while True:
            message = await receive()
            if message["type"] != "websocket.receive":
                return
            incoming = Outgoing.model_validate_json(message["text"])
            text = incoming.text
            if text == "bye":
                await send({"type": "websocket.close", "code": 4000, "reason": ""})
                return
            if text == "done":
                await send({"type": "websocket.close", "code": 1000, "reason": ""})
                return
            if text == "garbage":
                await send({"type": "websocket.send", "text": "not json"})
                continue
            await send(
                {
                    "type": "websocket.send",
                    "text": Incoming(text=incoming.text, shout=True).model_dump_json(),
                }
            )

    return app


@pytest.fixture
def scopes() -> list[dict[str, Any]]:
    return []


@pytest.fixture
async def chat(scopes: list[dict[str, Any]]) -> Any:
    transport = ASGIWebSocketTransport(make_app(scopes))
    async with httpx2.AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as http:
        yield ChatClient(http)


@pytest.mark.anyio
async def test_send_receive_and_request_forwarding(chat, scopes):
    async with chat.join("general", ticket="abc123", trace="abc") as ws:
        assert isinstance(ws, AsyncWebSocket)
        await ws.send(Outgoing(text="hi"))
        assert await ws.receive(timeout=2) == Incoming(text="hi", shout=True)

    scope = scopes[0]
    assert scope["path"] == "/rooms/general"
    assert scope["query_string"] == b"ticket=abc123"
    assert scope["subprotocols"] == ["chat.v1"]
    headers = dict(scope["headers"])
    assert headers[b"x-app"] == b"demo"
    assert headers[b"x-trace"] == b"abc"


@pytest.mark.anyio
async def test_iteration_ends_on_normal_close(chat):
    async with chat.join("general", ticket="t") as ws:
        await ws.send(Outgoing(text="a"))
        await ws.send(Outgoing(text="done"))
        received = [message.text async for message in ws]
    assert received == ["a"]


@pytest.mark.anyio
async def test_iteration_reraises_abnormal_close(chat):
    async with chat.join("general", ticket="t") as ws:
        await ws.send(Outgoing(text="bye"))
        with pytest.raises(WebSocketDisconnect) as exc_info:
            [message async for message in ws]
    assert exc_info.value.code == 4000


@pytest.mark.anyio
async def test_invalid_message_raises_validation_error(chat):
    async with chat.join("general", ticket="t") as ws:
        await ws.send(Outgoing(text="garbage"))
        with pytest.raises(ValidationError):
            await ws.receive(timeout=2)


class FakeSession:
    def __init__(self, frames: list[str | WebSocketDisconnect]) -> None:
        self.frames = frames
        self.sent: list[str] = []

    def send_text(self, data: str) -> None:
        self.sent.append(data)

    def receive_text(self, timeout: float | None = None) -> str:
        frame = self.frames.pop(0)
        if isinstance(frame, WebSocketDisconnect):
            raise frame
        return frame


@pytest.fixture
def sync_chat(monkeypatch: pytest.MonkeyPatch) -> tuple[ChatClient[Any], list[Any]]:
    calls: list[Any] = []
    session = FakeSession(
        ['{"text": "one"}', '{"text": "two"}', WebSocketDisconnect(1000)]
    )

    @contextmanager
    def fake_websocket(url: str, **options: Any) -> Generator[FakeSession]:
        calls.append((url, options, session))
        yield session

    http = httpx2.Client(base_url="http://testserver")
    monkeypatch.setattr(http, "websocket", fake_websocket)
    return ChatClient(http), calls


def test_sync_url_options_and_messages(sync_chat):
    chat, calls = sync_chat
    with chat.join("general", ticket="t") as ws:
        assert isinstance(ws, WebSocket)
        ws.send(Outgoing(text="hi"))
        assert ws.receive(timeout=1) == Incoming(text="one")
        assert [message.text for message in ws] == ["two"]

    url, options, session = calls[0]
    assert url == "/rooms/general"
    assert options["params"] == {"ticket": "t"}
    assert options["headers"] == {"X-App": "demo", "X-Trace": "t0"}
    assert options["subprotocols"] == ["chat.v1"]
    assert session.sent == ['{"text":"hi"}']
    assert ws.session is session


def test_sync_iteration_reraises_abnormal_close(monkeypatch):
    session = FakeSession([WebSocketDisconnect(1011)])

    @contextmanager
    def fake_websocket(_url: str, **_options: Any) -> Generator[FakeSession]:
        yield session

    http = httpx2.Client(base_url="http://testserver")
    monkeypatch.setattr(http, "websocket", fake_websocket)
    with (
        ChatClient(http).join("general", ticket="t") as ws,
        pytest.raises(WebSocketDisconnect),
    ):
        list(ws)


def test_rejects_wrong_return_annotation():
    with pytest.raises(TypeError, match="must be annotated"):

        class Bad(APIClient[ClientT]):
            @websocket("/ws")
            def connect(self) -> Incoming: ...


def test_rejects_body_parameter():
    with pytest.raises(TypeError, match="require a body-supporting method"):

        class Bad(APIClient[ClientT]):
            @websocket("/ws")
            def connect(
                self, data: Annotated[Outgoing, Body()]
            ) -> WebSocket[Outgoing, Incoming]: ...


def test_rejects_unknown_option():
    with pytest.raises(TypeError, match="unknown request option"):

        class Bad(APIClient[ClientT]):
            @websocket("/ws", bogus=1)  # type: ignore[call-arg]
            def connect(self) -> WebSocket[Outgoing, Incoming]: ...
