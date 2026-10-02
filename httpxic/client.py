from __future__ import annotations

from typing import TYPE_CHECKING, Any, Generic, TypeVar, overload

import httpx2
from typing_extensions import Unpack

instrument_client: Callable[[Any], None] | None
try:
    from opentelemetry.instrumentation.httpx import HTTPX2ClientInstrumentor

    instrument_client = HTTPX2ClientInstrumentor.instrument_client
except ImportError:
    instrument_client = None

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine
    from contextlib import AbstractAsyncContextManager, AbstractContextManager

    from .types import DecodeOptions, RequestOptions

__all__ = ["APIClient", "ClientT"]

ClientT = TypeVar("ClientT", httpx2.Client, httpx2.AsyncClient)


class APIClient(Generic[ClientT]):
    """Base class for declarative, type-safe HTTP API clients.

    Wraps a caller-owned ``httpx2`` client and never opens or closes it. The
    client type decides whether endpoints are called synchronously
    (``httpx2.Client``) or return coroutines (``httpx2.AsyncClient``).
    """

    def __init__(
        self,
        http_client: ClientT,
        *,
        instrument: bool = False,
        decode_options: DecodeOptions | None = None,
    ) -> None:
        if instrument:
            if instrument_client is None:
                msg = (
                    "instrument=True requires the 'opentelemetry' extra: "
                    "pip install 'httpxic[opentelemetry]'"
                )
                raise ImportError(msg)
            instrument_client(http_client)
        self.http: ClientT = http_client
        self.decode_options: DecodeOptions = decode_options or {}

    @property
    def is_async(self) -> bool:
        return isinstance(self.http, httpx2.AsyncClient)

    @overload
    def request(
        self: APIClient[httpx2.Client],
        method: str,
        url: str | httpx2.URL,
        **kwargs: Unpack[RequestOptions],
    ) -> httpx2.Response: ...

    @overload
    def request(
        self: APIClient[httpx2.AsyncClient],
        method: str,
        url: str | httpx2.URL,
        **kwargs: Unpack[RequestOptions],
    ) -> Coroutine[Any, Any, httpx2.Response]: ...

    def request(
        self, method: str, url: str | httpx2.URL, **kwargs: Unpack[RequestOptions]
    ) -> httpx2.Response | Coroutine[Any, Any, httpx2.Response]:
        """Send a request; the status code is not checked."""
        return self.http.request(method, url, **kwargs)

    @overload
    def stream(
        self: APIClient[httpx2.Client],
        method: str,
        url: str | httpx2.URL,
        **kwargs: Unpack[RequestOptions],
    ) -> AbstractContextManager[httpx2.Response]: ...

    @overload
    def stream(
        self: APIClient[httpx2.AsyncClient],
        method: str,
        url: str | httpx2.URL,
        **kwargs: Unpack[RequestOptions],
    ) -> AbstractAsyncContextManager[httpx2.Response]: ...

    def stream(
        self, method: str, url: str | httpx2.URL, **kwargs: Unpack[RequestOptions]
    ) -> (
        AbstractContextManager[httpx2.Response]
        | AbstractAsyncContextManager[httpx2.Response]
    ):
        """Open a response without reading its body, for streaming consumption.

        The status code is not checked.
        """
        return self.http.stream(method, url, **kwargs)
