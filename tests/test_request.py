import json
from typing import Any

import httpx
import httpx2
import pytest
import respx

from httpxic import APIClient, Call, ClientT, request
from tests.conftest import User, resolve

pytestmark = pytest.mark.anyio


def _user(response: httpx2.Response) -> User:
    return User.model_validate_json(response.content)


def _status_code(response: httpx2.Response) -> int:
    return response.status_code


class ManualClient(APIClient[ClientT]):
    @request()
    def current_user(self, auth_token: str) -> Call[User]:
        return Call(
            "GET",
            "/users/me",
            headers={"Authorization": f"Bearer {auth_token}"},
            parse=_user,
        )

    @request()
    def create_user(self, email: str, *, dry_run: bool) -> Call[User]:
        if "@" not in email:
            msg = f"invalid email {email!r}"
            raise ValueError(msg)
        return Call(
            "POST",
            "/users",
            params={"dry_run": dry_run},
            json={"email": email},
            parse=_user,
        )

    @request()
    def health(self) -> Call[int]:
        return Call("GET", "/health", raise_for_status=False, parse=_status_code)


@pytest.fixture
def manual_client(http: Any) -> ManualClient[Any]:
    return ManualClient(http)


async def test_parsed_response_is_returned(
    respx_mock: respx.MockRouter, manual_client: ManualClient[Any]
) -> None:
    route = respx_mock.get("/users/me").mock(
        return_value=httpx.Response(200, json={"id": 1, "email": "a@example.test"})
    )

    user = await resolve(manual_client.current_user("token"))

    assert user == User(id=1, email="a@example.test")
    assert route.calls.last.request.headers["Authorization"] == "Bearer token"


async def test_call_options_reach_the_request(
    respx_mock: respx.MockRouter, manual_client: ManualClient[Any]
) -> None:
    route = respx_mock.post("/users").mock(
        return_value=httpx.Response(201, json={"id": 2, "email": "b@example.test"})
    )

    user = await resolve(manual_client.create_user("b@example.test", dry_run=True))

    sent = route.calls.last.request
    assert user == User(id=2, email="b@example.test")
    assert dict(sent.url.params) == {"dry_run": "true"}
    assert json.loads(sent.content) == {"email": "b@example.test"}


async def test_method_errors_raise_before_anything_is_sent(
    respx_mock: respx.MockRouter, manual_client: ManualClient[Any]
) -> None:
    route = respx_mock.post("/users")

    with pytest.raises(ValueError, match="invalid email"):
        manual_client.create_user("nope", dry_run=False)

    assert not route.called


async def test_error_status_raises_before_parse(
    respx_mock: respx.MockRouter, manual_client: ManualClient[Any]
) -> None:
    respx_mock.get("/users/me").mock(return_value=httpx.Response(404))

    with pytest.raises(httpx2.HTTPStatusError):
        await resolve(manual_client.current_user("token"))


async def test_disabled_raise_for_status_passes_error_response_to_parse(
    respx_mock: respx.MockRouter, manual_client: ManualClient[Any]
) -> None:
    respx_mock.get("/health").mock(return_value=httpx.Response(503))

    assert await resolve(manual_client.health()) == 503


def test_async_def_method_raises_at_definition_time() -> None:
    with pytest.raises(TypeError, match="plain 'def'"):

        class _Broken(APIClient[ClientT]):
            @request()  # type: ignore[arg-type]
            async def current_user(self) -> Call[User]: ...
