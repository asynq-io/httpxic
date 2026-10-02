from typing import Annotated, Any

import httpx
import httpx2
import pytest
import respx
from pydantic import BaseModel

from httpxic import APIClient, ClientT, Header, NextRequest, paginated
from tests.conftest import collect

pytestmark = pytest.mark.anyio


class NumberedPage(BaseModel):
    data: list[int]
    page: int
    has_more: bool


class CursorPage(BaseModel):
    data: list[int]
    next_cursor: str | None


def next_page(page: NumberedPage) -> NextRequest | None:
    return {"params": {"page": page.page + 1}} if page.has_more else None


def next_cursor(page: CursorPage) -> NextRequest | None:
    if page.next_cursor is None:
        return None
    return {"headers": {"x-cursor": page.next_cursor}}


class PageClient(APIClient[ClientT]):
    @paginated("/shops/{shop_id}/items", next_request=next_page)
    def numbered(
        self, shop_id: int, tag: str | None = None, page: int | None = None
    ) -> NumberedPage: ...

    @paginated("/items", next_request=next_cursor)
    def cursor(
        self, cursor: Annotated[str | None, Header(alias="X-Cursor")] = None
    ) -> CursorPage: ...


@pytest.fixture
def page_client(http: Any) -> PageClient[Any]:
    return PageClient(http)


def numbered(page: int, *, has_more: bool) -> httpx.Response:
    return httpx.Response(
        200, json={"data": [page], "page": page, "has_more": has_more}
    )


async def test_pages_are_walked_until_next_request_returns_none(
    respx_mock: respx.MockRouter, page_client: PageClient[Any]
) -> None:
    route = respx_mock.get("/shops/7/items").mock(
        side_effect=[
            numbered(1, has_more=True),
            numbered(2, has_more=True),
            numbered(3, has_more=False),
        ]
    )

    pages = await collect(page_client.numbered(7, tag="new"))

    assert [page.data for page in pages] == [[1], [2], [3]]
    assert [dict(call.request.url.params) for call in route.calls] == [
        {"tag": "new"},
        {"tag": "new", "page": "2"},
        {"tag": "new", "page": "3"},
    ]


async def test_next_request_params_override_the_previous_ones(
    respx_mock: respx.MockRouter, page_client: PageClient[Any]
) -> None:
    route = respx_mock.get("/shops/7/items").mock(
        side_effect=[numbered(5, has_more=True), numbered(6, has_more=False)]
    )

    await collect(page_client.numbered(7, page=5))

    assert [call.request.url.params["page"] for call in route.calls] == ["5", "6"]


async def test_next_request_headers_replace_any_case_variant(
    respx_mock: respx.MockRouter, page_client: PageClient[Any]
) -> None:
    route = respx_mock.get("/items").mock(
        side_effect=[
            httpx.Response(200, json={"data": [1], "next_cursor": "b"}),
            httpx.Response(200, json={"data": [2], "next_cursor": None}),
        ]
    )

    pages = await collect(page_client.cursor(cursor="a"))

    assert [page.data for page in pages] == [[1], [2]]
    assert [call.request.headers.get_list("x-cursor") for call in route.calls] == [
        ["a"],
        ["b"],
    ]


async def test_no_page_is_requested_before_iteration(
    respx_mock: respx.MockRouter, page_client: PageClient[Any]
) -> None:
    route = respx_mock.get("/shops/7/items").mock(
        side_effect=[numbered(1, has_more=False)]
    )

    page_client.numbered(7)

    assert route.call_count == 0


async def test_error_status_raises(
    respx_mock: respx.MockRouter, page_client: PageClient[Any]
) -> None:
    respx_mock.get("/shops/7/items").mock(return_value=httpx.Response(500))

    with pytest.raises(httpx2.HTTPStatusError):
        await collect(page_client.numbered(7))
