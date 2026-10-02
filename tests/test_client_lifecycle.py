from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
import httpx2
import pytest

from tests.conftest import DemoClient, User, resolve

if TYPE_CHECKING:
    import respx

pytestmark = pytest.mark.anyio


@pytest.fixture
def user_route(respx_mock: respx.MockRouter) -> respx.Route:
    return respx_mock.get("/users/1").mock(
        return_value=httpx.Response(200, json={"id": 1, "email": "a@b.com"})
    )


@pytest.mark.usefixtures("user_route")
async def test_supplied_client_is_left_open(
    http: Any,
) -> None:
    api: DemoClient[Any] = DemoClient(http)

    user = await resolve(api.retrieve_user(1))

    assert user == User(id=1, email="a@b.com")
    assert api.http is http
    assert not http.is_closed


@pytest.mark.parametrize("instrument", [True, False])
def test_instrument_on_init(
    *, instrument: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    instrumented: list[Any] = []
    monkeypatch.setattr("httpxic.client.instrument_client", instrumented.append)

    with httpx2.Client() as http:
        DemoClient(http, instrument=instrument)

    assert instrumented == ([http] if instrument else [])


def test_instrument_without_extra_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("httpxic.client.instrument_client", None)

    with httpx2.Client() as http:
        DemoClient(http)
        with pytest.raises(ImportError, match="opentelemetry"):
            DemoClient(http, instrument=True)
