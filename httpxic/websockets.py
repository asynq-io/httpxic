from __future__ import annotations

import types
import typing
from contextlib import asynccontextmanager, contextmanager
from typing import TYPE_CHECKING, Any, Concatenate, Generic, Protocol, TypeVar, overload

from typing_extensions import Self, Unpack

try:
    from httpx2.websockets import WebSocketDisconnect
except ImportError as exc:  # pragma: no cover
    msg = "httpxic.websockets requires the 'ws' extra: pip install 'httpxic[ws]'"
    raise ImportError(msg) from exc

from .endpoints import (
    P,
    R,
    SelfT,
    _adapter,
    _BaseEndpoint,
    _return_type,
    _strip_annotated,
)
from .types import EndpointOptions

if TYPE_CHECKING:
    from collections.abc import (
        AsyncGenerator,
        AsyncIterator,
        Callable,
        Generator,
        Iterator,
    )
    from contextlib import AbstractAsyncContextManager, AbstractContextManager

    import httpx2
    from httpx2.websockets import AsyncWebSocketSession, WebSocketSession
    from pydantic import TypeAdapter

    from .client import APIClient
    from .types import DecodeOptions, EncodeOptions, RequestOptions

__all__ = ["AsyncWebSocket", "WebSocket", "WebSocketEndpoint", "websocket"]

S = TypeVar("S")

_NORMAL_CLOSURE = 1000


class WebSocketOptions(EndpointOptions, total=False):
    """Endpoint options plus the ``httpx2`` WebSocket session settings."""

    subprotocols: list[str]
    max_message_size_bytes: int
    queue_size: int
    keepalive_ping_interval_seconds: float | None
    keepalive_ping_timeout_seconds: float | None


class _TypedChannel(Generic[S, R]):
    def __init__(
        self,
        send_adapter: TypeAdapter[S],
        receive_adapter: TypeAdapter[R],
        encode_options: EncodeOptions,
        decode_options: DecodeOptions,
    ) -> None:
        self._send_adapter = send_adapter
        self._receive_adapter = receive_adapter
        self._encode_options = encode_options
        self._decode_options = decode_options

    def _dump(self, message: S) -> str:
        return self._send_adapter.dump_json(message, **self._encode_options).decode()

    def _load(self, text: str) -> R:
        return self._receive_adapter.validate_json(text, **self._decode_options)


class WebSocket(_TypedChannel[S, R]):
    """An open WebSocket sending ``S`` and receiving ``R`` as JSON text frames.

    ``session`` is the underlying ``httpx2`` session, for pings, binary frames
    and closing with a custom code.
    """

    def __init__(self, session: WebSocketSession, *args: Any) -> None:
        super().__init__(*args)
        self.session = session

    def send(self, message: S) -> None:
        self.session.send_text(self._dump(message))

    def receive(self, timeout: float | None = None) -> R:
        return self._load(self.session.receive_text(timeout))

    def __iter__(self) -> Iterator[R]:
        try:
            while True:
                yield self.receive()
        except WebSocketDisconnect as exc:
            if exc.code != _NORMAL_CLOSURE:
                raise


class AsyncWebSocket(_TypedChannel[S, R]):
    """Async counterpart of :class:`WebSocket`."""

    def __init__(self, session: AsyncWebSocketSession, *args: Any) -> None:
        super().__init__(*args)
        self.session = session

    async def send(self, message: S) -> None:
        await self.session.send_text(self._dump(message))

    async def receive(self, timeout: float | None = None) -> R:
        text = await self.session.receive_text(timeout)
        return self._load(text)

    async def __aiter__(self) -> AsyncIterator[R]:
        try:
            while True:
                yield await self.receive()
        except WebSocketDisconnect as exc:
            if exc.code != _NORMAL_CLOSURE:
                raise


def _message_types(func: Any, return_type: Any) -> tuple[Any, Any]:
    """Unwrap ``S`` and ``R`` of a ``-> WebSocket[S, R]``/``AsyncWebSocket[S, R]``."""
    if typing.get_origin(return_type) not in {WebSocket, AsyncWebSocket}:
        msg = (
            f"{func.__qualname__}: @websocket endpoints must be annotated "
            f"'-> WebSocket[<sent model>, <received model>]' or "
            f"'-> AsyncWebSocket[<sent model>, <received model>]'"
        )
        raise TypeError(msg)
    send_type, receive_type = typing.get_args(return_type)
    return _strip_annotated(send_type), _strip_annotated(receive_type)


class WebSocketEndpoint(_BaseEndpoint[P, R], Generic[P, S, R]):
    """A declared WebSocket; opens as a context manager yielding the typed socket."""

    _option_keys = WebSocketOptions.__optional_keys__

    def __init__(
        self,
        func: Callable[..., Any],
        path: str,
        *,
        serializer_options: EncodeOptions | None,
        request_options: WebSocketOptions,
    ) -> None:
        hints = typing.get_type_hints(func, include_extras=True)
        send_type, receive_type = _message_types(func, _return_type(func, hints))
        super().__init__(
            func,
            "GET",
            path,
            serializer_options=serializer_options,
            raise_for_status=False,
            request_options=request_options,
        )
        self._send_adapter = _adapter(send_type)
        self._receive_adapter = _adapter(receive_type)

    @staticmethod
    def _message_type(func: Any, return_type: Any) -> Any:
        return _message_types(func, return_type)[1]

    @overload
    def __get__(self, instance: None, owner: type[Any]) -> Self: ...

    @overload
    def __get__(
        self, instance: APIClient[httpx2.Client], owner: type[Any]
    ) -> Callable[P, AbstractContextManager[WebSocket[S, R]]]: ...

    @overload
    def __get__(
        self, instance: APIClient[httpx2.AsyncClient], owner: type[Any]
    ) -> Callable[P, AbstractAsyncContextManager[AsyncWebSocket[S, R]]]: ...

    def __get__(
        self, instance: APIClient[Any] | None, owner: type[Any]
    ) -> Self | Callable[..., Any]:
        if instance is None:
            return self
        return types.MethodType(self, instance)

    def __call__(
        self, client: APIClient[Any], /, *args: P.args, **kwargs: P.kwargs
    ) -> (
        AbstractContextManager[WebSocket[S, R]]
        | AbstractAsyncContextManager[AsyncWebSocket[S, R]]
    ):
        url, options = self._prepare(client, args, kwargs)
        connect = self._aconnect if client.is_async else self._connect
        return connect(client, url, options)

    def _channel_args(self, client: APIClient[Any]) -> tuple[Any, ...]:
        return (
            self._send_adapter,
            self._receive_adapter,
            self._config.serializer_options,
            client.decode_options,
        )

    @contextmanager
    def _connect(
        self, client: APIClient[httpx2.Client], url: str, options: RequestOptions
    ) -> Generator[WebSocket[S, R]]:
        with client.http.websocket(url, **_session_options(options)) as session:
            yield WebSocket(session, *self._channel_args(client))

    @asynccontextmanager
    async def _aconnect(
        self, client: APIClient[httpx2.AsyncClient], url: str, options: RequestOptions
    ) -> AsyncGenerator[AsyncWebSocket[S, R]]:
        async with client.http.websocket(url, **_session_options(options)) as session:
            yield AsyncWebSocket(session, *self._channel_args(client))


def _session_options(options: RequestOptions) -> dict[str, Any]:
    return {**options}


class _WebSocketDecorator(Protocol):
    def __call__(
        self,
        func: Callable[Concatenate[SelfT, P], WebSocket[S, R] | AsyncWebSocket[S, R]],
        /,
    ) -> WebSocketEndpoint[P, S, R]: ...


def websocket(
    path: str,
    *,
    serializer_options: EncodeOptions | None = None,
    **options: Unpack[WebSocketOptions],
) -> _WebSocketDecorator:
    """Declare the decorated method as a WebSocket connection to ``path``.

    Declare it as a plain ``def`` returning ``WebSocket[Sent, Received]`` (or
    ``AsyncWebSocket[Sent, Received]``); calling it returns a context manager -
    ``with`` on an ``httpx2.Client``, ``async with`` on an ``httpx2.AsyncClient`` -
    that yields the open socket. Messages are JSON text frames, validated
    against ``Received`` and serialized from ``Sent``. A failed handshake raises
    ``httpx2.websockets.WebSocketUpgradeError``.
    """

    def wrap(
        func: Callable[Concatenate[SelfT, P], WebSocket[S, R] | AsyncWebSocket[S, R]],
    ) -> WebSocketEndpoint[P, S, R]:
        return WebSocketEndpoint(
            func,
            path,
            serializer_options=serializer_options,
            request_options=options,
        )

    return wrap
