from __future__ import annotations

from typing import TYPE_CHECKING, Concatenate, Literal, Protocol

from typing_extensions import Unpack

from .endpoints import Endpoint, P, R, SelfT, SSEEndpoint

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Iterator

    from .types import EncodeOptions, EndpointOptions

__all__ = [
    "delete",
    "get",
    "head",
    "options",
    "patch",
    "post",
    "put",
    "sse",
]


class _EndpointDecorator(Protocol):
    def __call__(
        self, func: Callable[Concatenate[SelfT, P], R], /
    ) -> Endpoint[P, R]: ...


class _SSEDecorator(Protocol):
    def __call__(
        self,
        func: Callable[Concatenate[SelfT, P], Iterator[R] | AsyncIterator[R]],
        /,
    ) -> SSEEndpoint[P, R]: ...


def _make_decorator(
    method: str,
    path: str,
    serializer_options: EncodeOptions | None,
    options: EndpointOptions,
    *,
    raise_for_status: bool,
) -> _EndpointDecorator:
    def wrap(func: Callable[Concatenate[SelfT, P], R]) -> Endpoint[P, R]:
        return Endpoint(
            func,
            method,
            path,
            serializer_options=serializer_options,
            raise_for_status=raise_for_status,
            request_options=options,
        )

    return wrap


def get(
    path: str,
    *,
    raise_for_status: bool = True,
    **options: Unpack[EndpointOptions],
) -> _EndpointDecorator:
    """Declare the decorated method as a ``GET`` request to ``path``."""
    return _make_decorator(
        "GET", path, None, options, raise_for_status=raise_for_status
    )


def post(
    path: str,
    *,
    serializer_options: EncodeOptions | None = None,
    raise_for_status: bool = True,
    **options: Unpack[EndpointOptions],
) -> _EndpointDecorator:
    """Declare the decorated method as a ``POST`` request to ``path``."""
    return _make_decorator(
        "POST", path, serializer_options, options, raise_for_status=raise_for_status
    )


def put(
    path: str,
    *,
    serializer_options: EncodeOptions | None = None,
    raise_for_status: bool = True,
    **options: Unpack[EndpointOptions],
) -> _EndpointDecorator:
    """Declare the decorated method as a ``PUT`` request to ``path``."""
    return _make_decorator(
        "PUT", path, serializer_options, options, raise_for_status=raise_for_status
    )


def patch(
    path: str,
    *,
    serializer_options: EncodeOptions | None = None,
    raise_for_status: bool = True,
    **options: Unpack[EndpointOptions],
) -> _EndpointDecorator:
    """Declare the decorated method as a ``PATCH`` request to ``path``."""
    return _make_decorator(
        "PATCH", path, serializer_options, options, raise_for_status=raise_for_status
    )


def delete(
    path: str,
    *,
    raise_for_status: bool = True,
    **options: Unpack[EndpointOptions],
) -> _EndpointDecorator:
    """Declare the decorated method as a ``DELETE`` request to ``path``."""
    return _make_decorator(
        "DELETE", path, None, options, raise_for_status=raise_for_status
    )


def head(
    path: str,
    *,
    raise_for_status: bool = True,
    **options: Unpack[EndpointOptions],
) -> _EndpointDecorator:
    """Declare the decorated method as a ``HEAD`` request to ``path``."""
    return _make_decorator(
        "HEAD", path, None, options, raise_for_status=raise_for_status
    )


def options(
    path: str,
    *,
    raise_for_status: bool = True,
    **options: Unpack[EndpointOptions],
) -> _EndpointDecorator:
    """Declare the decorated method as an ``OPTIONS`` request to ``path``."""
    return _make_decorator(
        "OPTIONS", path, None, options, raise_for_status=raise_for_status
    )


def sse(
    path: str,
    *,
    method: Literal["GET", "POST"] = "GET",
    serializer_options: EncodeOptions | None = None,
    raise_for_status: bool = True,
    **options: Unpack[EndpointOptions],
) -> _SSEDecorator:
    """Declare the decorated method as a server-sent events stream from ``path``.

    Declare it as a plain ``def`` returning ``Iterator[Event]`` or
    ``AsyncIterator[Event]``; on an ``httpx2.Client`` it yields with ``for``, on
    an ``httpx2.AsyncClient`` with ``async for``. Every dispatched event is
    validated against ``Event`` from its ``data`` field - unless ``Event`` is
    ``ServerSentEvent``, in which case the decoded event is yielded as it
    arrived, giving access to its type, id and retry hint.

    Note that the read timeout of an idle stream is the client's; pass e.g.
    ``timeout=httpx2.Timeout(5.0, read=None)`` for streams that may pause longer
    than that.
    """

    def wrap(
        func: Callable[Concatenate[SelfT, P], Iterator[R] | AsyncIterator[R]],
    ) -> SSEEndpoint[P, R]:
        return SSEEndpoint(
            func,
            method,
            path,
            serializer_options=serializer_options,
            raise_for_status=raise_for_status,
            request_options=options,
        )

    return wrap
