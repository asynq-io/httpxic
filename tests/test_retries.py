from typing import Any

import httpx
import httpx2
import pytest
import respx
from tenacity import RetryError, retry, stop_after_attempt

from httpxic import APIClient, ClientT, get, paginated
from tests.conftest import User, collect, resolve
from tests.test_pagination import NumberedPage, next_page, numbered

pytestmark = pytest.mark.anyio

_retry = retry(stop=stop_after_attempt(3))
_retry_reraise = retry(stop=stop_after_attempt(2), reraise=True)


def _user() -> httpx.Response:
    return httpx.Response(200, json={"id": 1, "email": "a@example.test"})


class RetryClient(APIClient[ClientT]):
    @get("/users/{user_id}", retry=_retry)
    def retrieve_user(self, user_id: int) -> User: ...

    @get("/users/{user_id}", retry=_retry_reraise)
    def retrieve_user_reraise(self, user_id: int) -> User: ...

    @paginated("/shops/{shop_id}/items", next_request=next_page, retry=_retry)
    def numbered(self, shop_id: int, page: int | None = None) -> NumberedPage: ...


@pytest.fixture
def retry_client(http: Any) -> RetryClient[Any]:
    return RetryClient(http)


async def test_failed_requests_are_retried_until_one_succeeds(
    respx_mock: respx.MockRouter, retry_client: RetryClient[Any]
) -> None:
    route = respx_mock.get("/users/1").mock(
        side_effect=[httpx.Response(500), httpx.Response(500), _user()]
    )

    user = await resolve(retry_client.retrieve_user(1))

    assert user == User(id=1, email="a@example.test")
    assert route.call_count == 3


async def test_exhausted_retries_raise_retry_error(
    respx_mock: respx.MockRouter, retry_client: RetryClient[Any]
) -> None:
    route = respx_mock.get("/users/1").mock(return_value=httpx.Response(500))

    with pytest.raises(RetryError) as exc_info:
        await resolve(retry_client.retrieve_user(1))

    assert isinstance(exc_info.value.last_attempt.exception(), httpx2.HTTPStatusError)
    assert route.call_count == 3


async def test_exhausted_retries_reraise_the_last_error(
    respx_mock: respx.MockRouter, retry_client: RetryClient[Any]
) -> None:
    route = respx_mock.get("/users/1").mock(return_value=httpx.Response(503))

    with pytest.raises(httpx2.HTTPStatusError):
        await resolve(retry_client.retrieve_user_reraise(1))

    assert route.call_count == 2


async def test_failed_page_is_retried_without_refetching_previous_pages(
    respx_mock: respx.MockRouter, retry_client: RetryClient[Any]
) -> None:
    route = respx_mock.get("/shops/7/items").mock(
        side_effect=[
            numbered(1, has_more=True),
            httpx.Response(500),
            numbered(2, has_more=False),
        ]
    )

    pages = await collect(retry_client.numbered(7))

    assert [page.data for page in pages] == [[1], [2]]
    assert [dict(call.request.url.params) for call in route.calls] == [
        {},
        {"page": "2"},
        {"page": "2"},
    ]
