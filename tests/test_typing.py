from collections.abc import AsyncIterator, Coroutine, Iterator
from contextlib import AbstractAsyncContextManager, AbstractContextManager
from typing import Any

import httpx2
from pydantic import BaseModel
from tenacity import retry, stop_after_attempt
from typing_extensions import assert_type

from httpxic import (
    APIClient,
    Call,
    ClientT,
    NextRequest,
    get,
    paginated,
    request,
    sse,
)
from httpxic.endpoints import Endpoint


class Item(BaseModel):
    id: int


class ItemPage(BaseModel):
    items: list[Item]
    next: int | None


def next_items(page: ItemPage) -> NextRequest | None:
    return None if page.next is None else {"params": {"page": page.next}}


def parse_item(response: httpx2.Response) -> Item:
    return Item.model_validate_json(response.content)


class ItemClient(APIClient[ClientT]):
    @get("/items/{item_id}")
    def get_item(self, item_id: int) -> Item: ...

    @get("/items/{item_id}", retry=retry(stop=stop_after_attempt(3)))
    def get_item_retried(self, item_id: int) -> Item: ...

    @paginated(
        "/items", next_request=next_items, retry=retry(stop=stop_after_attempt(3))
    )
    def list_items_retried(self, page: int | None = None) -> ItemPage: ...

    @sse("/items")
    def watch_sync(self) -> Iterator[Item]: ...

    @sse("/items")
    def watch_async(self) -> AsyncIterator[Item]: ...

    @paginated("/items", next_request=next_items)
    def list_items(self, page: int | None = None) -> ItemPage: ...

    @request()
    def fetch_item(self, item_id: int) -> Call[Item]:
        return Call("GET", f"/items/{item_id}", parse=parse_item)

    @request(retry=retry(stop=stop_after_attempt(3)))
    def fetch_item_retried(self, item_id: int) -> Call[Item]:
        return Call("GET", f"/items/{item_id}", parse=parse_item)


def check_sync(client: ItemClient[httpx2.Client]) -> None:
    assert_type(client.get_item(1), Item)
    assert_type(client.get_item_retried(1), Item)
    assert_type(client.list_items_retried(), Iterator[ItemPage])
    assert_type(client.watch_sync(), Iterator[Item])
    assert_type(client.list_items(), Iterator[ItemPage])
    assert_type(client.fetch_item(1), Item)
    assert_type(client.fetch_item_retried(1), Item)
    assert_type(client.request("GET", "/"), httpx2.Response)
    assert_type(client.stream("GET", "/"), AbstractContextManager[httpx2.Response])


def check_async(client: ItemClient[httpx2.AsyncClient]) -> None:
    _ = assert_type(client.get_item(1), Coroutine[Any, Any, Item])
    _ = assert_type(client.get_item_retried(1), Coroutine[Any, Any, Item])
    assert_type(client.list_items_retried(), AsyncIterator[ItemPage])
    assert_type(client.watch_async(), AsyncIterator[Item])
    assert_type(client.list_items(), AsyncIterator[ItemPage])
    _ = assert_type(client.fetch_item(1), Coroutine[Any, Any, Item])
    _ = assert_type(client.fetch_item_retried(1), Coroutine[Any, Any, Item])
    _ = assert_type(client.request("GET", "/"), Coroutine[Any, Any, httpx2.Response])
    assert_type(client.stream("GET", "/"), AbstractAsyncContextManager[httpx2.Response])


def test_class_attribute_is_the_endpoint() -> None:
    endpoint: Endpoint[..., Item] = ItemClient.get_item

    assert isinstance(endpoint, Endpoint)
