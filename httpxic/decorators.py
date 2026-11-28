from __future__ import annotations

from typing import TYPE_CHECKING, Concatenate, Literal, Protocol

from typing_extensions import Unpack

from .endpoints import (
    Endpoint,
    P,
    PaginatedEndpoint,
    R,
    RequestEndpoint,
    SelfT,
    SSEEndpoint,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Iterator

    from .endpoints import Call
    from .types import EncodeOptions, EndpointOptions, NextRequest, RetryDecorator

__all__ = [
    "delete",
    "get",
    "head",
    "options",
    "paginated",
    "patch",
    "post",
    "put",
    "request",
    "sse",
]


class _EndpointDecorator(Protocol):
    def __call__(
        self, func: Callable[Concatenate[SelfT, P], R], /
    ) -> Endpoint[P, R]: ...


class _RequestDecorator(Protocol):
    def __call__(
        self, func: Callable[Concatenate[SelfT, P], Call[R]], /
    ) -> RequestEndpoint[P, R]: ...


class _SSEDecorator(Protocol):
    def __call__(
        self,
        func: Callable[Concatenate[SelfT, P], Iterator[R] | AsyncIterator[R]],
        /,
    ) -> SSEEndpoint[P, R]: ...


class _PaginatedDecorator(Protocol[R]):
    def __call__(
        self, func: Callable[Concatenate[SelfT, P], R], /
    ) -> PaginatedEndpoint[P, R]: ...


def _make_decorator(  # noqa: PLR0913
    method: str,
    path: str,
    *,
    serializer_options: EncodeOptions | None,
    options: EndpointOptions,
    raise_for_status: bool,
    retry: RetryDecorator | None,
) -> _EndpointDecorator:
    def wrap(func: Callable[Concatenate[SelfT, P], R]) -> Endpoint[P, R]:
        return Endpoint(
            func,
            method,
            path,
            serializer_options=serializer_options,
            raise_for_status=raise_for_status,
            request_options=options,
            retry=retry,
        )

    return wrap


def get(
    path: str,
    *,
    raise_for_status: bool = True,
    retry: RetryDecorator | None = None,
    **options: Unpack[EndpointOptions],
) -> _EndpointDecorator:
    """Declare the decorated method as a ``GET`` request to ``path``."""
    return _make_decorator(
        "GET",
        path,
        serializer_options=None,
        options=options,
        raise_for_status=raise_for_status,
        retry=retry,
    )


def post(
    path: str,
    *,
    serializer_options: EncodeOptions | None = None,
    raise_for_status: bool = True,
    retry: RetryDecorator | None = None,
    **options: Unpack[EndpointOptions],
) -> _EndpointDecorator:
    """Declare the decorated method as a ``POST`` request to ``path``."""
    return _make_decorator(
        "POST",
        path,
        serializer_options=serializer_options,
        options=options,
        raise_for_status=raise_for_status,
        retry=retry,
    )


def put(
    path: str,
    *,
    serializer_options: EncodeOptions | None = None,
    raise_for_status: bool = True,
    retry: RetryDecorator | None = None,
    **options: Unpack[EndpointOptions],
) -> _EndpointDecorator:
    """Declare the decorated method as a ``PUT`` request to ``path``."""
    return _make_decorator(
        "PUT",
        path,
        serializer_options=serializer_options,
        options=options,
        raise_for_status=raise_for_status,
        retry=retry,
    )


def patch(
    path: str,
    *,
    serializer_options: EncodeOptions | None = None,
    raise_for_status: bool = True,
    retry: RetryDecorator | None = None,
    **options: Unpack[EndpointOptions],
) -> _EndpointDecorator:
    """Declare the decorated method as a ``PATCH`` request to ``path``."""
    return _make_decorator(
        "PATCH",
        path,
        serializer_options=serializer_options,
        options=options,
        raise_for_status=raise_for_status,
        retry=retry,
    )


def delete(
    path: str,
    *,
    raise_for_status: bool = True,
    retry: RetryDecorator | None = None,
    **options: Unpack[EndpointOptions],
) -> _EndpointDecorator:
    """Declare the decorated method as a ``DELETE`` request to ``path``."""
    return _make_decorator(
        "DELETE",
        path,
        serializer_options=None,
        options=options,
        raise_for_status=raise_for_status,
        retry=retry,
    )


def head(
    path: str,
    *,
    raise_for_status: bool = True,
    retry: RetryDecorator | None = None,
    **options: Unpack[EndpointOptions],
) -> _EndpointDecorator:
    """Declare the decorated method as a ``HEAD`` request to ``path``."""
    return _make_decorator(
        "HEAD",
        path,
        serializer_options=None,
        options=options,
        raise_for_status=raise_for_status,
        retry=retry,
    )


def options(
    path: str,
    *,
    raise_for_status: bool = True,
    retry: RetryDecorator | None = None,
    **options: Unpack[EndpointOptions],
) -> _EndpointDecorator:
    """Declare the decorated method as an ``OPTIONS`` request to ``path``."""
    return _make_decorator(
        "OPTIONS",
        path,
        serializer_options=None,
        options=options,
        raise_for_status=raise_for_status,
        retry=retry,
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


def paginated(
    path: str,
    *,
    next_request: Callable[[R], NextRequest | None],
    retry: RetryDecorator | None = None,
    **options: Unpack[EndpointOptions],
) -> _PaginatedDecorator[R]:
    """Declare the decorated method as a paginated ``GET`` request to ``path``.

    On an ``httpx2.Client`` it yields every parsed page with ``for``, on an
    ``httpx2.AsyncClient`` with ``async for``, requesting each page only when
    iteration reaches it. ``next_request`` receives the page just parsed and
    returns the ``params``/``headers`` to merge over the previous request for
    the next page, or ``None`` when it was the last one. ``retry`` wraps the
    request of every page on its own, so pages already yielded are not refetched.
    """

    def wrap(func: Callable[Concatenate[SelfT, P], R]) -> PaginatedEndpoint[P, R]:
        return PaginatedEndpoint(
            func,
            path,
            next_request=next_request,
            request_options=options,
            retry=retry,
        )

    return wrap


def request(*, retry: RetryDecorator | None = None) -> _RequestDecorator:
    """Declare the decorated method as a hand-written request.

    The method returns a ``Call`` describing what to send and how to parse the
    response; httpxic sends it - awaiting on an ``httpx2.AsyncClient`` - and
    checks the status in between. ``retry`` wraps the send, the status check
    and ``parse``; the method itself runs once per call.
    """

    def wrap(func: Callable[Concatenate[SelfT, P], Call[R]]) -> RequestEndpoint[P, R]:
        return RequestEndpoint(func, retry=retry)

    return wrap
