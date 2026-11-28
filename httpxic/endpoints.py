from __future__ import annotations

import collections.abc
import enum
import functools
import inspect
import itertools
import re
import types
import typing
from dataclasses import dataclass, field
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    Generic,
    TypeVar,
    cast,
    overload,
)
from urllib.parse import quote

import httpx2
from httpx2 import ServerSentEvent
from pydantic import BaseModel, TypeAdapter
from typing_extensions import ParamSpec, Self, Unpack

from .exceptions import EmptyResponseError
from .params import Body, Param, Path, Query
from .types import EncodeOptions, EndpointOptions, NextRequest, RequestOptions

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Coroutine, Iterator, Mapping

    from .client import APIClient
    from .types import DecodeOptions, RetryDecorator

__all__ = [
    "Call",
    "Endpoint",
    "PaginatedEndpoint",
    "RequestEndpoint",
    "SSEEndpoint",
]

P = ParamSpec("P")
R = TypeVar("R")
T = TypeVar("T")
SelfT = TypeVar("SelfT", bound="APIClient[Any]")

_PATH_PATTERN = re.compile(r"\{(\w+)\}")
_BODY_METHODS = frozenset({"PATCH", "POST", "PUT"})
_ALIAS_KINDS = frozenset({"cookie", "header", "query"})
_BODY_KINDS = frozenset({"body", "file", "form"})
_SUPPORTED_KINDS = _ALIAS_KINDS | _BODY_KINDS | {"path"}
_VAR_KINDS = frozenset(
    {inspect.Parameter.VAR_KEYWORD, inspect.Parameter.VAR_POSITIONAL}
)
_COOKIE_HEADER = "Cookie"
_CONTENT_TYPE = "Content-Type"
_JSON_CONTENT_TYPE = "application/json"
_COOKIE_SEPARATOR = "; "
# RFC 6265: control characters, whitespace, double quote, comma, semicolon and
# backslash are not allowed in cookie names or values.
_COOKIE_FORBIDDEN = re.compile(r'[\x00-\x20\x7f",;\\]')
_ADAPTER_CACHE_SIZE = 1024
_NO_HEADERS: Mapping[str, str] = {}
_SSE_HEADERS: Mapping[str, str] = {
    "Accept": "text/event-stream",
    "Cache-Control": "no-store",
}
_ITERATOR_ORIGINS = frozenset(
    {
        collections.abc.AsyncGenerator,
        collections.abc.AsyncIterable,
        collections.abc.AsyncIterator,
        collections.abc.Generator,
        collections.abc.Iterable,
        collections.abc.Iterator,
    }
)


@functools.lru_cache(maxsize=_ADAPTER_CACHE_SIZE)
def _adapter(tp: Any) -> TypeAdapter[Any]:
    """Reuse the adapter for a type; endpoints keep the one they were built with."""
    return TypeAdapter(tp)


@dataclass(slots=True)
class _ResolvedParam:
    marker: Param | Body
    name: str

    @property
    def kind(self) -> str:
        return self.marker.kind

    @property
    def alias(self) -> str | None:
        """Explicit alias of the marker, or ``None`` when it cannot be aliased."""
        return self.marker.alias if isinstance(self.marker, Param) else None

    @property
    def field_name(self) -> str:
        """Name used on the wire: the alias when set, the parameter name otherwise."""
        return self.alias or self.name


@dataclass(slots=True)
class _EndpointConfig:
    qualname: str
    signature: inspect.Signature
    path: str
    params: list[_ResolvedParam]
    has_body_param: bool
    body_adapter: TypeAdapter[Any] | None
    serializer_options: EncodeOptions
    response_adapter: TypeAdapter[Any] | None
    response_allows_none: bool
    raw_response: bool
    default_headers: Mapping[str, str]
    raise_for_status: bool


def _empty_alias_buckets() -> dict[str, dict[str, Any]]:
    return {kind: {} for kind in _ALIAS_KINDS}


def _empty_multipart_buckets() -> dict[str, dict[str, Any]]:
    return {"file": {}, "form": {}}


@dataclass(slots=True)
class _CollectedValues:
    path: dict[str, str] = field(default_factory=dict)
    alias: dict[str, dict[str, Any]] = field(default_factory=_empty_alias_buckets)
    multipart: dict[str, dict[str, Any]] = field(
        default_factory=_empty_multipart_buckets
    )
    body: Any = None


def _strip_annotated(tp: Any) -> Any:
    if typing.get_origin(tp) is typing.Annotated:
        return typing.get_args(tp)[0]
    return tp


def _marker_from_annotation(tp: Any) -> Param | Body | None:
    if typing.get_origin(tp) is typing.Annotated:
        for meta in typing.get_args(tp)[1:]:
            if isinstance(meta, (Param, Body)):
                return meta
    elif typing.get_origin(tp) is typing.Union:
        for arg in typing.get_args(tp):
            marker = _marker_from_annotation(arg)
            if marker is not None:
                return marker
    return None


def _allows_none(tp: Any) -> bool:
    return tp is None or tp is type(None) or type(None) in typing.get_args(tp)


def _event_type(func: Any, return_type: Any) -> Any:
    """Unwrap the event type of an ``-> Iterator[Event]``/``AsyncIterator[Event]``."""
    args = typing.get_args(return_type) or (None,)
    event_type = (
        _strip_annotated(args[0])
        if typing.get_origin(return_type) in _ITERATOR_ORIGINS
        else None
    )
    if event_type is None or event_type is type(None):
        msg = (
            f"{func.__qualname__}: @sse endpoints must be annotated "
            f"'-> Iterator[<event model>]' or '-> AsyncIterator[<event model>]', "
            f"where the event model is either "
            f"ServerSentEvent or a type the event data is validated against"
        )
        raise TypeError(msg)
    return event_type


def _return_type(func: Any, hints: dict[str, Any]) -> Any:
    if "return" not in hints:
        msg = (
            f"{func.__qualname__}: missing return annotation — annotate the return type "
            f"explicitly (use '-> None' for endpoints that discard the response body)"
        )
        raise TypeError(msg)
    return _strip_annotated(hints["return"])


def _implicit_marker(
    func: Any,
    name: str,
    path_names: frozenset[str],
    *,
    has_body: bool,
    body_found: bool,
) -> Param | Body:
    if name in path_names:
        return Path()
    if not has_body:
        return Query()
    if body_found:
        msg = (
            f"{func.__qualname__}: unannotated parameter {name!r} is ambiguous on a "
            f"POST/PUT/PATCH endpoint — annotate it explicitly with Body(), Query(), etc."
        )
        raise TypeError(msg)
    return Body()


def _categorize_params(
    func: Any,
    signature: inspect.Signature,
    path_names: frozenset[str],
    hints: dict[str, Any],
    *,
    has_body: bool,
) -> list[_ResolvedParam]:
    params: list[_ResolvedParam] = []
    body_found = False

    # the first parameter receives the client, whatever it is named
    for name, param in itertools.islice(signature.parameters.items(), 1, None):
        if param.kind in _VAR_KINDS:
            continue
        marker = _marker_from_annotation(hints.get(name))
        if marker is None:
            marker = _implicit_marker(
                func, name, path_names, has_body=has_body, body_found=body_found
            )
        body_found = body_found or marker.kind in _BODY_KINDS
        params.append(_ResolvedParam(marker, name))

    return params


def _body_adapter(
    params: list[_ResolvedParam], hints: dict[str, Any]
) -> TypeAdapter[Any] | None:
    for p in params:
        if p.kind == "body":
            tp = _strip_annotated(hints.get(p.name))
            return _adapter(tp) if tp is not None else None
    return None


def _validate_params(
    func: Any,
    params: list[_ResolvedParam],
    path_names: frozenset[str],
    *,
    has_body: bool,
) -> None:
    unsupported = [p for p in params if p.kind not in _SUPPORTED_KINDS]
    if unsupported:
        kinds = ", ".join(sorted({repr(p.kind) for p in unsupported}))
        supported = ", ".join(sorted(_SUPPORTED_KINDS))
        msg = (
            f"{func.__qualname__}: unsupported marker kind(s) {kinds} — "
            f"supported kinds are {supported}"
        )
        raise TypeError(msg)

    unused = path_names - {p.name for p in params if p.kind == "path"}
    if unused:
        missing = ", ".join(f"{{{n}}}" for n in sorted(unused))
        msg = f"{func.__qualname__}: path placeholder(s) {missing} have no corresponding parameter"
        raise TypeError(msg)

    stray = [p.name for p in params if p.kind == "path" and p.name not in path_names]
    if stray:
        names = ", ".join(repr(n) for n in stray)
        msg = f"{func.__qualname__}: path parameter(s) {names} have no matching placeholder in the URL"
        raise TypeError(msg)

    body_params = [p for p in params if p.kind in _BODY_KINDS]
    if body_params and not has_body:
        kinds = ", ".join(sorted({p.kind for p in body_params}))
        msg = (
            f"{func.__qualname__}: {kinds} parameters require a body-supporting method"
        )
        raise TypeError(msg)

    json_params = [p for p in body_params if p.kind == "body"]
    if len(json_params) > 1:
        names = ", ".join(repr(p.name) for p in json_params)
        msg = f"{func.__qualname__}: multiple body parameters ({names}) are ambiguous — only one is allowed"
        raise TypeError(msg)
    if json_params and len(body_params) > 1:
        msg = f"{func.__qualname__}: Body() cannot be combined with Form()/File() parameters"
        raise TypeError(msg)


def _validate_query_models(
    func: Any, params: list[_ResolvedParam], hints: dict[str, Any]
) -> None:
    owners: dict[str, str] = {}
    for p in params:
        if p.kind != "query":
            continue
        tp = _strip_annotated(hints.get(p.name))
        if isinstance(tp, type) and issubclass(tp, BaseModel):
            wire_names = [
                f.serialization_alias or n for n, f in tp.model_fields.items()
            ]
        else:
            wire_names = [p.field_name]
        for wire_name in wire_names:
            if (owner := owners.setdefault(wire_name, p.name)) != p.name:
                msg = (
                    f"{func.__qualname__}: query parameter {wire_name!r} of "
                    f"{p.name!r} conflicts with {owner!r}"
                )
                raise TypeError(msg)


def _normalize_value(value: Any) -> Any:
    """Unwrap enums (also inside lists/tuples) so they serialize by value."""
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, (list, tuple)):
        return [_normalize_value(item) for item in value]
    return value


def _header_value(value: Any) -> str | bytes:
    """Render a header value; httpx2 only accepts ``str`` and ``bytes``."""
    value = _normalize_value(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (str, bytes)):
        return value
    return str(value)


def _quote_path_value(value: Any) -> str:
    quoted = quote(str(_normalize_value(value)), safe="")
    if quoted in {".", ".."}:
        # httpx2 resolves dot-segments per RFC 3986, so a literal "." or ".."
        # would escape its path segment; encode the dots to keep it in place.
        return quoted.replace(".", "%2E")
    return quoted


def _model_params(model: BaseModel) -> dict[str, Any]:
    return model.model_dump(mode="json", by_alias=True, exclude_none=True)


def _collect_values(
    params: list[_ResolvedParam], arguments: dict[str, Any]
) -> _CollectedValues:
    collected = _CollectedValues()
    for p in params:
        value = arguments[p.name]
        if p.kind == "path":
            collected.path[p.name] = _quote_path_value(value)
        elif p.kind == "query" and isinstance(value, BaseModel):
            collected.alias["query"].update(_model_params(value))
        elif p.kind == "form" and isinstance(value, BaseModel):
            collected.multipart["form"].update(_model_params(value))
        elif p.kind in _ALIAS_KINDS:
            if value is not None:
                render = _header_value if p.kind == "header" else _normalize_value
                collected.alias[p.kind][p.field_name] = render(value)
        elif p.kind == "body":
            collected.body = value
        elif value is not None:
            collected.multipart[p.kind][p.field_name] = value
    return collected


def _build_url(path: str, path_values: dict[str, str]) -> str:
    if not path_values:
        return path
    return _PATH_PATTERN.sub(lambda match: path_values[match.group(1)], path)


def _form_parts(form: Mapping[str, Any]) -> list[tuple[str, tuple[None, str | bytes]]]:
    """Render form fields as multipart parts, repeating list values.

    httpx2 only encodes multipart when ``files`` is non-empty, so plain fields
    go there as filename-less parts, which are sent like ordinary form data.
    """
    return [
        (name, (None, _header_value(item)))
        for name, value in form.items()
        for item in (value if isinstance(value, (list, tuple)) else [value])
    ]


def _apply_body(
    config: _EndpointConfig,
    collected: _CollectedValues,
    options: RequestOptions,
    content_type: str,
) -> None:
    form, files = collected.multipart["form"], collected.multipart["file"]
    if form and not files and _is_multipart(content_type):
        options["files"] = _form_parts(form)
    else:
        if form:
            options["data"] = form
        if files:
            options["files"] = files
    if not config.has_body_param:
        return
    if not _is_json(content_type):
        if collected.body is not None:
            options["content"] = collected.body
        return
    if config.body_adapter is not None:
        options["content"] = config.body_adapter.dump_json(
            collected.body, **config.serializer_options
        )
    else:
        options["json"] = collected.body


def _cookie_pair(name: str, value: Any) -> str:
    """Render one ``name=value`` cookie pair, rejecting RFC 6265 violations."""
    for part in (name, str(value)):
        if _COOKIE_FORBIDDEN.search(part):
            msg = (
                f"cookie {name!r}: {part!r} contains a character forbidden in "
                f"the Cookie header (control characters, whitespace, and "
                f"'\",;\\' are not allowed)"
            )
            raise ValueError(msg)
    return f"{name}={value}"


def _merge_cookie_header(headers: dict[str, Any], cookies: dict[str, Any]) -> None:
    """Fold ``Cookie()`` values into a single RFC 6265 ``Cookie`` request header.

    A ``Header(alias="Cookie")`` declared on the same endpoint keeps its casing
    and stays in front; the ``Cookie()`` pairs are appended after it, so neither
    side is dropped.
    """
    key = _header_key(headers, _COOKIE_HEADER) or _COOKIE_HEADER
    pairs = [_cookie_pair(name, value) for name, value in cookies.items()]
    explicit = headers.get(key)
    if explicit:
        pairs.insert(0, str(explicit))
    headers[key] = _COOKIE_SEPARATOR.join(pairs)


def _header_key(headers: Mapping[str, Any], name: str) -> str | None:
    return next((key for key in headers if key.lower() == name.lower()), None)


def _override_headers(headers: dict[str, Any], overrides: Mapping[str, Any]) -> None:
    """Set ``overrides`` on ``headers``, replacing any case variant of a name."""
    for name, value in overrides.items():
        existing = _header_key(headers, name)
        if existing is not None:
            del headers[existing]
        headers[name] = value


def _build_headers(
    config: _EndpointConfig,
    collected: _CollectedValues,
    endpoint_headers: Mapping[str, str],
) -> dict[str, Any]:
    headers: dict[str, Any] = dict(config.default_headers)
    _override_headers(headers, endpoint_headers)
    _override_headers(headers, collected.alias["header"])
    if config.has_body_param and _header_key(headers, _CONTENT_TYPE) is None:
        headers[_CONTENT_TYPE] = _JSON_CONTENT_TYPE
    if collected.alias["cookie"]:
        _merge_cookie_header(headers, collected.alias["cookie"])
    return headers


def _evaluate(
    value: Mapping[str, T] | Callable[[], Mapping[str, T]],
) -> Mapping[str, T]:
    return value() if callable(value) else value


def _content_type(headers: dict[str, Any]) -> Any:
    """Return the request content type, dropping a multipart one without a boundary.

    httpx2 keeps an explicit ``Content-Type`` over the one it generates, so a
    bare ``multipart/form-data`` would leave the body unparseable.
    """
    key = _header_key(headers, _CONTENT_TYPE)
    if key is None:
        return ""
    content_type = headers[key]
    if _is_multipart(content_type) and "boundary=" not in str(content_type).lower():
        del headers[key]
    return content_type


def _prepare_request(
    config: _EndpointConfig, arguments: dict[str, Any], endpoint: EndpointOptions
) -> tuple[str, RequestOptions]:
    collected = _collect_values(config.params, arguments)
    options = cast("RequestOptions", {**endpoint})
    # the endpoint's own params/headers may be callables; never pass those on
    options.pop("params", None)
    options.pop("headers", None)
    query = {**_evaluate(endpoint.get("params", {})), **collected.alias["query"]}
    if query:
        options["params"] = query
    endpoint_headers = _evaluate(endpoint.get("headers", {}))
    headers = _build_headers(config, collected, endpoint_headers)
    content_type = _content_type(headers)
    if headers:
        options["headers"] = headers
    _apply_body(config, collected, options, content_type)
    return _build_url(config.path, collected.path), options


def _parse_response(
    config: _EndpointConfig, response: httpx2.Response, decode_options: DecodeOptions
) -> Any:
    if config.raise_for_status:
        response.raise_for_status()
    if config.raw_response:
        return response
    if not response.content:
        if config.response_allows_none:
            return None
        raise EmptyResponseError(config.qualname, response.status_code)
    if config.response_adapter is None:
        return None
    return config.response_adapter.validate_json(response.content, **decode_options)


def _parse_event(
    config: _EndpointConfig,
    event: ServerSentEvent,
    decode_options: DecodeOptions,
) -> Any:
    """Validate one event's ``data`` field, or pass the event through untouched."""
    if config.response_adapter is None:
        return event
    return config.response_adapter.validate_json(event.data, **decode_options)


def _serializer_options(overrides: EncodeOptions | None) -> EncodeOptions:
    return cast("EncodeOptions", {"by_alias": True, **(overrides or {})})


def _essence(media_type: str) -> str:
    return media_type.partition(";")[0].strip().lower()


def _is_json(media_type: str) -> bool:
    essence = _essence(media_type)
    return essence == "application/json" or essence.endswith("+json")


def _is_multipart(media_type: str) -> bool:
    return _essence(media_type) == "multipart/form-data"


def _build_config(  # noqa: PLR0913
    func: Any,
    method: str,
    path: str,
    *,
    serializer_options: EncodeOptions | None,
    raise_for_status: bool,
    message_type: Callable[[Any, Any], Any],
    stream: bool = False,
) -> _EndpointConfig:
    has_body = method in _BODY_METHODS
    path_names = frozenset(_PATH_PATTERN.findall(path))
    signature = inspect.signature(func)
    hints = typing.get_type_hints(func, include_extras=True)
    return_type = message_type(func, _return_type(func, hints))
    params = _categorize_params(func, signature, path_names, hints, has_body=has_body)
    _validate_params(func, params, path_names, has_body=has_body)
    _validate_query_models(func, params, hints)
    raw_response = return_type is (ServerSentEvent if stream else httpx2.Response)
    return _EndpointConfig(
        qualname=func.__qualname__,
        signature=signature,
        path=path,
        params=params,
        has_body_param=any(p.kind == "body" for p in params),
        body_adapter=_body_adapter(params, hints),
        serializer_options=_serializer_options(serializer_options),
        response_adapter=None
        if raw_response or return_type is type(None)
        else _adapter(return_type),
        response_allows_none=_allows_none(return_type),
        raw_response=raw_response,
        default_headers=_SSE_HEADERS if stream else _NO_HEADERS,
        raise_for_status=raise_for_status,
    )


def _no_retry(func: Callable[..., Any]) -> Callable[..., Any]:
    return func


def _reject_coroutine_function(func: Callable[..., Any]) -> None:
    if inspect.iscoroutinefunction(func):
        msg = (
            f"{func.__qualname__}: declare endpoints with a plain 'def' - the "
            f"httpx2 client passed to APIClient decides whether calls are async"
        )
        raise TypeError(msg)


class _MethodDescriptor(Generic[P, R]):
    @overload
    def __get__(self, instance: None, owner: type[Any]) -> Self: ...

    @overload
    def __get__(
        self, instance: APIClient[httpx2.Client], owner: type[Any]
    ) -> Callable[P, R]: ...

    @overload
    def __get__(
        self, instance: APIClient[httpx2.AsyncClient], owner: type[Any]
    ) -> Callable[P, Coroutine[Any, Any, R]]: ...

    def __get__(
        self, instance: APIClient[Any] | None, owner: type[Any]
    ) -> Self | Callable[..., Any]:
        if instance is None:
            return self
        return types.MethodType(self, instance)

    def __call__(
        self, client: APIClient[Any], /, *args: P.args, **kwargs: P.kwargs
    ) -> Any:
        raise NotImplementedError


class _BaseEndpoint(Generic[P, R]):
    _stream: ClassVar[bool] = False
    _option_keys: ClassVar[frozenset[str]] = EndpointOptions.__optional_keys__
    __name__: str

    def __init__(  # noqa: PLR0913
        self,
        func: Callable[..., Any],
        method: str,
        path: str,
        *,
        serializer_options: EncodeOptions | None,
        raise_for_status: bool,
        request_options: EndpointOptions,
        retry: RetryDecorator | None = None,
    ) -> None:
        _reject_coroutine_function(func)
        unknown = request_options.keys() - self._option_keys
        if unknown:
            names = ", ".join(sorted(unknown))
            msg = f"{func.__qualname__}: unknown request option(s) {names}"
            raise TypeError(msg)
        self._config = _build_config(
            func,
            method,
            path,
            serializer_options=serializer_options,
            raise_for_status=raise_for_status,
            message_type=self._message_type,
            stream=self._stream,
        )
        self._method = method
        self._request_options = request_options
        decorate = retry or _no_retry
        self._send = decorate(self._send_once)
        self._asend = decorate(self._asend_once)
        functools.update_wrapper(self, func)

    @staticmethod
    def _message_type(_func: Any, return_type: Any, /) -> Any:
        return return_type

    def _send_once(
        self, client: APIClient[httpx2.Client], url: str, options: RequestOptions
    ) -> Any:
        response = client.request(self._method, url, **options)
        return _parse_response(self._config, response, client.decode_options)

    async def _asend_once(
        self, client: APIClient[httpx2.AsyncClient], url: str, options: RequestOptions
    ) -> Any:
        response = await client.request(self._method, url, **options)
        return _parse_response(self._config, response, client.decode_options)

    def _bind(
        self, client: APIClient[Any], args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> dict[str, Any]:
        bound = self._config.signature.bind(client, *args, **kwargs)
        bound.apply_defaults()
        return bound.arguments

    def _prepare(
        self, client: APIClient[Any], args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> tuple[str, RequestOptions]:
        arguments = self._bind(client, args, kwargs)
        return _prepare_request(self._config, arguments, self._request_options)

    def __call__(
        self, client: APIClient[Any], /, *args: P.args, **kwargs: P.kwargs
    ) -> Any:
        raise NotImplementedError


class Endpoint(_BaseEndpoint[P, R], _MethodDescriptor[P, R]):
    """A declared request; returns ``R``, or a coroutine of it on an async client."""

    def __call__(
        self, client: APIClient[Any], /, *args: P.args, **kwargs: P.kwargs
    ) -> R | Coroutine[Any, Any, R]:
        url, options = self._prepare(client, args, kwargs)
        send = self._asend if client.is_async else self._send
        return cast("R | Coroutine[Any, Any, R]", send(client, url, options))


class _IteratorEndpoint(_BaseEndpoint[P, R]):
    @overload
    def __get__(self, instance: None, owner: type[Any]) -> Self: ...

    @overload
    def __get__(
        self, instance: APIClient[httpx2.Client], owner: type[Any]
    ) -> Callable[P, Iterator[R]]: ...

    @overload
    def __get__(
        self, instance: APIClient[httpx2.AsyncClient], owner: type[Any]
    ) -> Callable[P, AsyncIterator[R]]: ...

    def __get__(
        self, instance: APIClient[Any] | None, owner: type[Any]
    ) -> Self | Callable[..., Any]:
        if instance is None:
            return self
        return types.MethodType(self, instance)

    def __call__(
        self, client: APIClient[Any], /, *args: P.args, **kwargs: P.kwargs
    ) -> Iterator[R] | AsyncIterator[R]:
        arguments = self._bind(client, args, kwargs)
        if client.is_async:
            return self._aiter(client, arguments)
        return self._iter(client, arguments)

    def _iter(self, client: APIClient[Any], arguments: dict[str, Any]) -> Iterator[R]:
        raise NotImplementedError

    def _aiter(
        self, client: APIClient[httpx2.AsyncClient], arguments: dict[str, Any]
    ) -> AsyncIterator[R]:
        raise NotImplementedError


class SSEEndpoint(_IteratorEndpoint[P, R]):
    """A declared event stream; an iterator of ``R``, async on an async client."""

    _stream = True
    _message_type = staticmethod(_event_type)

    def _iter(self, client: APIClient[Any], arguments: dict[str, Any]) -> Iterator[R]:
        url, options = _prepare_request(self._config, arguments, self._request_options)
        with client.http.sse(url, method=self._method, **options) as source:
            response = source.response
            if self._config.raise_for_status and not response.is_success:
                response.read()
                response.raise_for_status()
            for event in source:
                yield cast(
                    "R", _parse_event(self._config, event, client.decode_options)
                )

    async def _aiter(
        self, client: APIClient[httpx2.AsyncClient], arguments: dict[str, Any]
    ) -> AsyncIterator[R]:
        url, options = _prepare_request(self._config, arguments, self._request_options)
        async with client.http.sse(url, method=self._method, **options) as source:
            response = source.response
            if self._config.raise_for_status and not response.is_success:
                await response.aread()
                response.raise_for_status()
            async for event in source:
                yield cast(
                    "R", _parse_event(self._config, event, client.decode_options)
                )


class PaginatedEndpoint(_IteratorEndpoint[P, R]):
    """A declared paginated ``GET``; iterates its pages, async on an async client."""

    def __init__(
        self,
        func: Callable[..., Any],
        path: str,
        *,
        next_request: Callable[[R], NextRequest | None],
        request_options: EndpointOptions,
        retry: RetryDecorator | None,
    ) -> None:
        super().__init__(
            func,
            "GET",
            path,
            serializer_options=None,
            raise_for_status=True,
            request_options=request_options,
            retry=retry,
        )
        self._next_request = next_request

    def _next_options(self, options: RequestOptions, page: R) -> RequestOptions | None:
        update = self._next_request(page)
        if update is None:
            return None
        params = {**cast("Mapping[str, Any]", options.get("params") or {})}
        params.update(update.get("params", {}))
        headers = {**cast("Mapping[str, Any]", options.get("headers") or {})}
        _override_headers(headers, update.get("headers", {}))
        return {**options, "params": params, "headers": headers}

    def _iter(self, client: APIClient[Any], arguments: dict[str, Any]) -> Iterator[R]:
        url, first = _prepare_request(self._config, arguments, self._request_options)
        options: RequestOptions | None = first
        while options is not None:
            page = cast("R", self._send(client, url, options))
            yield page
            options = self._next_options(options, page)

    async def _aiter(
        self, client: APIClient[httpx2.AsyncClient], arguments: dict[str, Any]
    ) -> AsyncIterator[R]:
        url, first = _prepare_request(self._config, arguments, self._request_options)
        options: RequestOptions | None = first
        while options is not None:
            page = cast("R", await self._asend(client, url, options))
            yield page
            options = self._next_options(options, page)


class Call(Generic[R]):
    """What a ``@request`` method sends, and how its response becomes ``R``.

    ``parse`` receives the response after ``raise_for_status()``, which is
    skipped with ``raise_for_status=False``.
    """

    __slots__ = ("method", "options", "parse", "raise_for_status", "url")

    def __init__(
        self,
        method: str,
        url: str,
        *,
        parse: Callable[[httpx2.Response], R],
        raise_for_status: bool = True,
        **options: Unpack[RequestOptions],
    ) -> None:
        self.method = method
        self.url = url
        self.parse = parse
        self.raise_for_status = raise_for_status
        self.options = options

    def resolve(self, response: httpx2.Response) -> R:
        if self.raise_for_status:
            response.raise_for_status()
        return self.parse(response)


class RequestEndpoint(_MethodDescriptor[P, R]):
    """A hand-written request; returns ``R``, or a coroutine of it on an async client."""

    __name__: str

    def __init__(
        self, func: Callable[..., Call[R]], *, retry: RetryDecorator | None
    ) -> None:
        _reject_coroutine_function(func)
        self._func = func
        decorate = retry or _no_retry
        self._send = decorate(self._send_once)
        self._asend = decorate(self._asend_once)
        functools.update_wrapper(self, func)

    def _send_once(self, client: APIClient[httpx2.Client], call: Call[R]) -> R:
        response = client.request(call.method, call.url, **call.options)
        return call.resolve(response)

    async def _asend_once(
        self, client: APIClient[httpx2.AsyncClient], call: Call[R]
    ) -> R:
        response = await client.request(call.method, call.url, **call.options)
        return call.resolve(response)

    def __call__(
        self, client: APIClient[Any], /, *args: P.args, **kwargs: P.kwargs
    ) -> R | Coroutine[Any, Any, R]:
        call = self._func(client, *args, **kwargs)
        send = self._asend if client.is_async else self._send
        return cast("R | Coroutine[Any, Any, R]", send(client, call))
