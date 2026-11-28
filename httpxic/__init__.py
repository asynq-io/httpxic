from importlib.metadata import version

from httpx2 import ServerSentEvent

from .client import APIClient, ClientT
from .decorators import (
    delete,
    get,
    head,
    options,
    paginated,
    patch,
    post,
    put,
    request,
    sse,
)
from .endpoints import Call
from .exceptions import EmptyResponseError, HttpxicError
from .params import Body, Cookie, File, Form, Header, Param, Path, Query
from .types import (
    DecodeOptions,
    EncodeOptions,
    EndpointOptions,
    NextRequest,
    RequestOptions,
    RetryDecorator,
)

__version__ = version("httpxic")

__all__ = [
    "APIClient",
    "Body",
    "Call",
    "ClientT",
    "Cookie",
    "DecodeOptions",
    "EmptyResponseError",
    "EncodeOptions",
    "EndpointOptions",
    "File",
    "Form",
    "Header",
    "HttpxicError",
    "NextRequest",
    "Param",
    "Path",
    "Query",
    "RequestOptions",
    "RetryDecorator",
    "ServerSentEvent",
    "__version__",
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
