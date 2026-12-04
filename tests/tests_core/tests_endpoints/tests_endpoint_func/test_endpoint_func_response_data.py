"""Tests for calls to endpoints that declare a response data type with `RestResponse[...]`

Every request goes through the real REST client to a mocked transport.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import wraps
from typing import Any, Generic, TypeAlias

import httpx2
import pytest
from common_libs.clients.rest_client import AsyncRestClient, RestClient, RestResponse
from httpx2 import HTTPStatusError
from pytest_mock import MockerFixture

from api_client_core import APIClient, BaseAPI, Endpoint, endpoint
from api_client_core.types import ResponseModelError

if sys.version_info >= (3, 13):
    from typing import TypeVar
else:
    from typing_extensions import TypeVar

pytest.importorskip("pydantic")

from pydantic import BaseModel, ConfigDict

ModelT = TypeVar("ModelT")
ItemT = TypeVar("ItemT")

USER_DATA = {"name": "Ann"}
ERROR_DATA = {"detail": "not found"}
EVENT_DATA = {"name": "launch", "at": "2026-01-01T00:00:00Z"}


@dataclass
class User:
    name: str


@dataclass
class Summary:
    name: str
    length: int = 0


@dataclass
class StrictEvent:
    __pydantic_config__ = ConfigDict(strict=True)

    name: str
    at: datetime


UserResponse: TypeAlias = RestResponse[User]

UNRESOLVABLE_API_SOURCE = """
from api_client_core import BaseAPI, endpoint
from common_libs.clients.rest_client import RestResponse

class UnresolvableAPI(BaseAPI):
    @endpoint.get("/user")
    def unresolved_return(self, size: int = 1) -> RestResponse[Undefined]: ...

    @endpoint.get("/user")
    def unresolved_other(self) -> Undefined: ...

    @endpoint.get("/user")
    def unresolved_parameter(self, value: Undefined = None) -> RestResponse[User]: ...
"""


PEP_695_API_SOURCE = """
from api_client_core import BaseAPI, endpoint
from common_libs.clients.rest_client import RestResponse

class ResourceAPI[ModelT](BaseAPI):
    @endpoint.get("/user")
    def fetch(self) -> RestResponse[ModelT]: ...

class UserResourceAPI(ResourceAPI[User]): ...
"""


def json_response(status_code: int, data: Any) -> httpx2.Response:
    """Build a response whose content is read from a stream, as a real transport delivers it"""
    return httpx2.Response(
        status_code,
        stream=httpx2.ByteStream(json.dumps(data).encode()),
        headers={"content-type": "application/json"},
    )


class Server:
    """Serves the test endpoints and records the paths that were requested"""

    def __init__(self) -> None:
        self.paths: list[str] = []
        self.job_states = ["pending", "done"]

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.paths.append(request.url.path)
        match request.url.path:
            case "/api/missing":
                return json_response(404, ERROR_DATA)
            case "/api/mismatch":
                return json_response(200, {"name": 1})
            case "/api/job":
                return json_response(200, {"name": self.job_states.pop(0)})
            case "/api/event":
                return json_response(200, EVENT_DATA)
            case "/api/page":
                return json_response(200, {"items": [USER_DATA]})
            case _:
                return json_response(200, USER_DATA)


class Client(APIClient):
    app_name = "typed-test"


@endpoint.decorator
def spy_decorator(f: Callable[..., Any]) -> Callable[..., Any]:
    """A registered decorator that records the data it sees"""

    @wraps(f)
    def wrapper(func: Any, *args: Any, **kwargs: Any) -> Any:
        return _record_data(func, f(func, *args, **kwargs), "decorator")

    return wrapper


@endpoint.decorator
def fall_back_to_user(f: Callable[..., Any]) -> Callable[..., Any]:
    """A registered decorator that returns the response of another typed endpoint instead"""

    @wraps(f)
    def wrapper(func: Any, *args: Any, **kwargs: Any) -> Any:
        return func._instance.get_user()

    return wrapper


@endpoint.decorator
def as_async_generator(f: Callable[..., Any]) -> Callable[..., Any]:
    """A registered sync decorator that turns a call of an async client into an async generator"""

    @wraps(f)
    def wrapper(*args: Any, **kwargs: Any) -> AsyncGenerator[Any]:
        async def generate() -> AsyncGenerator[Any]:
            yield await f(*args, **kwargs)

        return generate()

    return wrapper


@endpoint.decorator
def as_task(f: Callable[..., Any]) -> Callable[..., Any]:
    """A registered sync decorator that runs a call of an async client as a task"""

    @wraps(f)
    def wrapper(*args: Any, **kwargs: Any) -> asyncio.Task[Any]:
        return asyncio.ensure_future(f(*args, **kwargs))

    return wrapper


@endpoint.decorator
def as_coroutine_function(f: Callable[..., Any]) -> Callable[..., Any]:
    """A registered decorator that is an `async def`, for an async client"""

    @wraps(f)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        return await f(*args, **kwargs)

    return wrapper


def _record_data(func: Any, result: Any, source: str) -> Any:
    seen = func._instance.seen
    if asyncio.iscoroutine(result):

        async def record_when_done() -> Any:
            r = await result
            seen.append((source, r.response))
            return r

        return record_when_done()
    seen.append((source, result.response))
    return result


class UsersAPI(BaseAPI):
    def __init__(self, api_client: APIClient) -> None:
        super().__init__(api_client)
        self.seen: list[tuple[str, Any]] = []

    def post_request_hook(
        self, endpoint: Endpoint[Any], response: RestResponse | None, exception: Any, *path_params: Any, **params: Any
    ) -> None:
        if response is not None:
            self.seen.append((f"hook:{endpoint.func_name}", response.response))

    @endpoint.get("/user")
    def get_user(self) -> RestResponse[User]: ...

    @endpoint.get("/user")
    def get_untyped(self) -> RestResponse: ...

    @endpoint.get("/missing")
    def get_missing(self) -> RestResponse[User]: ...

    @endpoint.get("/mismatch")
    def get_mismatch(self) -> RestResponse[User]: ...

    @endpoint.get("/job")
    def get_job(self) -> RestResponse[User]: ...

    @endpoint.get("/event")
    def get_event(self) -> RestResponse[StrictEvent]: ...

    @endpoint.get("/user")
    def get_alias(self) -> UserResponse: ...

    @endpoint.get("/user")
    def custom_body(self) -> RestResponse[User]:
        if self.api_client.async_mode:
            return self._custom_body_async()
        r = self.rest_client.get("/user")
        self.seen.append(("function_body", r.response))
        return r

    async def _custom_body_async(self) -> RestResponse:
        r = await self.rest_client.get("/user")
        self.seen.append(("function_body", r.response))
        return r

    @endpoint.get("/user")
    def nested_untyped(self) -> RestResponse:
        return self.get_user()

    @endpoint.get("/user")
    def nested_summary(self) -> RestResponse[Summary]:
        return self.get_user()

    @spy_decorator
    @endpoint.get("/user")
    def decorated(self) -> RestResponse[User]: ...

    @fall_back_to_user
    @endpoint.get("/user")
    def fallback_summary(self) -> RestResponse[Summary]: ...

    @as_async_generator
    @endpoint.get("/user")
    def generated(self) -> RestResponse[User]: ...

    @as_async_generator
    @endpoint.get("/user")
    def generated_untyped(self) -> RestResponse: ...

    @as_task
    @endpoint.get("/user")
    def scheduled(self) -> RestResponse[User]: ...

    @as_task
    @endpoint.get("/user")
    def scheduled_untyped(self) -> RestResponse: ...

    @as_coroutine_function
    @endpoint.get("/user")
    def awaited(self) -> RestResponse[User]: ...


class WrappedAPI(BaseAPI):
    def __init__(self, api_client: APIClient) -> None:
        super().__init__(api_client)
        self.seen: list[tuple[str, Any]] = []

    def request_wrapper(self) -> list[Callable[..., Any]]:
        def spy(f: Callable[..., Any]) -> Callable[..., Any]:
            @wraps(f)
            def wrapper(func: Any, *args: Any, **kwargs: Any) -> Any:
                return _record_data(func, f(func, *args, **kwargs), "wrapper")

            return wrapper

        return [spy]

    @endpoint.get("/user")
    def get_user(self) -> RestResponse[User]: ...


class CrudAPI(BaseAPI, Generic[ModelT]):
    @endpoint.get("/user")
    def fetch(self) -> RestResponse[ModelT]: ...


class UserCrudAPI(CrudAPI[User]):
    pass


class ItemPage(BaseModel, Generic[ItemT]):
    items: list[ItemT]


class PageCrudAPI(BaseAPI, Generic[ModelT]):
    @endpoint.get("/page")
    def fetch_page(self) -> RestResponse[ItemPage[ModelT]]: ...


class UserPageCrudAPI(PageCrudAPI[User]):
    pass


@pytest.fixture
def server() -> Server:
    """The mocked server of one test"""
    return Server()


@pytest.fixture(params=[False, True], ids=["sync", "async"])
def async_mode(request: pytest.FixtureRequest) -> bool:
    """Whether the test uses an async client"""
    return request.param


@pytest.fixture
def invoke(server: Server, async_mode: bool) -> Callable[..., Any]:
    """Run a call against an API class instance, on its own event loop for an async client"""

    def run(call: Callable[[Any], Any], api_class: type[BaseAPI] = UsersAPI, **client_options: Any) -> Any:
        transport = httpx2.MockTransport(server)
        rest_client_class = AsyncRestClient if async_mode else RestClient
        rest_client = rest_client_class("https://example.com/api", transport=transport)
        api = api_class(Client(rest_client=rest_client, async_mode=async_mode, **client_options))
        if not async_mode:
            return call(api)

        async def run_on_loop() -> Any:
            result = call(api)
            return await result if asyncio.iscoroutine(result) else result

        return asyncio.run(run_on_loop())

    return run


class TestTypedCall:
    """Tests for the response of a call to a typed endpoint"""

    @pytest.mark.parametrize("func_name", ["get_user", "get_alias", "custom_body", "decorated"])
    def test_response_is_the_declared_type(self, invoke: Callable[..., Any], func_name: str) -> None:
        """Test that reading `response` gives the declared type"""
        r = invoke(lambda api: getattr(api, func_name)())

        assert isinstance(r, RestResponse)
        assert r.response == User("Ann")

    def test_strict_response_model_accepts_the_values_json_has_for_it(self, invoke: Callable[..., Any]) -> None:
        """Test that a strict type accepts the JSON content of a real response, such as an ISO 8601 string"""
        r = invoke(lambda api: api.get_event())

        assert r.response == StrictEvent("launch", datetime(2026, 1, 1, tzinfo=UTC))

    def test_bound_endpoint_and_endpoint_object_are_typed(self, invoke: Callable[..., Any]) -> None:
        """Test that calls through `Endpoint` and `bind()` are typed too"""
        through_endpoint = invoke(lambda api: api.get_user.endpoint(api.api_client))
        through_bind = invoke(lambda api: api.get_user.endpoint.bind(api.api_client)())

        assert through_endpoint.response == User("Ann")
        assert through_bind.response == User("Ann")

    def test_failed_call_keeps_the_error_data(self, invoke: Callable[..., Any]) -> None:
        """Test that a non-2xx response exposes the raw error data"""
        r = invoke(lambda api: api.get_missing())

        assert r.status_code == 404
        assert r.response == ERROR_DATA

    def test_mismatch_does_not_fail_the_call(self, invoke: Callable[..., Any]) -> None:
        """Test that data that doesn't match fails only when read"""
        r = invoke(lambda api: api.get_mismatch())

        assert r.ok
        with pytest.raises(ResponseModelError, match=r"^GET /api/mismatch \(200\): response\.name: "):
            _ = r.response

    @pytest.mark.parametrize(
        ("func_name", "expected_response"),
        [("get_missing", ERROR_DATA), ("get_user", User("Ann"))],
    )
    def test_raise_on_error(self, invoke: Callable[..., Any], func_name: str, expected_response: Any) -> None:
        """Test that `raise_on_error` applies to typed endpoints, and that an expected status is exempt"""
        r = invoke(lambda api: getattr(api, func_name).with_expected_status(200, 404)(), raise_on_error=True)

        assert r.response == expected_response

    def test_raise_on_error_raises_for_a_typed_endpoint(self, invoke: Callable[..., Any]) -> None:
        """Test that a failed typed call raises under `raise_on_error`"""
        with pytest.raises(HTTPStatusError):
            invoke(lambda api: api.get_missing(), raise_on_error=True)

    def test_stream_response_is_unchanged(self, invoke: Callable[..., Any], async_mode: bool) -> None:
        """Test that a streamed response of a typed endpoint has no data, as for any endpoint"""

        def stream(api: UsersAPI) -> Any:
            if not async_mode:
                with api.get_user.stream() as r:
                    return r.response

            async def stream_async() -> Any:
                async with api.get_user.stream() as r:
                    return r.response

            return stream_async()

        assert invoke(stream) is None

    @pytest.mark.parametrize(
        ("api_class", "expected_response"),
        [(UserCrudAPI, User("Ann")), (CrudAPI, USER_DATA)],
    )
    def test_generic_api_class(
        self, invoke: Callable[..., Any], api_class: type[BaseAPI], expected_response: Any
    ) -> None:
        """Test that the type a subclass binds is used, and that an unbound type variable leaves the data raw"""
        r = invoke(lambda api: api.fetch(), api_class=api_class)

        assert r.response == expected_response

    def test_generic_api_class_binds_the_type_inside_a_pydantic_generic_model(self, invoke: Callable[..., Any]) -> None:
        """Test that the type a subclass binds is also used for a type variable inside a Pydantic generic model"""
        r = invoke(lambda api: api.fetch_page(), api_class=UserPageCrudAPI)

        assert r.response.items == [User("Ann")]


class TestWhoSeesTheRawData:
    """Tests for which code receives the raw data of a typed endpoint, and which the typed one"""

    @pytest.mark.parametrize(
        ("api_class", "func_name", "raw_readers"),
        [
            (UsersAPI, "custom_body", ["function_body", "hook:custom_body"]),
            (UsersAPI, "decorated", ["hook:decorated", "decorator"]),
            (WrappedAPI, "get_user", ["wrapper"]),
        ],
    )
    def test_hooks_custom_bodies_wrappers_and_decorators_see_the_raw_data(
        self, invoke: Callable[..., Any], api_class: type[BaseAPI], func_name: str, raw_readers: list[str]
    ) -> None:
        """Test that code that runs for every endpoint receives the data as the server sent it"""

        def call(api: Any) -> Any:
            result = getattr(api, func_name)()

            if not asyncio.iscoroutine(result):
                return api, result

            async def finish() -> Any:
                return api, await result

            return finish()

        api, r = invoke(call, api_class=api_class)

        assert api.seen == [(reader, USER_DATA) for reader in raw_readers]
        assert r.response == User("Ann")

    def test_polling_condition_sees_the_typed_data(self, invoke: Callable[..., Any], server: Server) -> None:
        """Test that a `with_polling()` condition receives the declared type"""
        r = invoke(lambda api: api.get_job.with_polling(lambda r: r.response.name == "done", interval=0)())

        assert r.response == User("done")
        assert server.paths == ["/api/job", "/api/job"], "Polling did not stop at the first finished job"

    def test_retry_condition_sees_the_typed_data(self, invoke: Callable[..., Any], server: Server) -> None:
        """Test that a `with_retry()` condition receives the declared type"""
        r = invoke(
            lambda api: api.get_job.with_retry(lambda r: r.response.name == "pending", num_retries=3, retry_after=0)()
        )

        assert r.response == User("done")
        assert server.paths == ["/api/job", "/api/job"], "The retry did not stop at the first finished job"

    def test_pagination_sees_the_typed_data(self, invoke: Callable[..., Any], async_mode: bool) -> None:
        """Test that `with_pagination()` passes typed responses to its callback and to the caller"""
        names: list[str] = []

        def get_next(r: RestResponse) -> dict[str, Any] | None:
            names.append(r.response.name)
            return None

        def paginate(api: UsersAPI) -> Any:
            pages = api.get_user.with_pagination(get_next)()
            if not async_mode:
                return [page.response for page in pages]

            async def collect() -> list[Any]:
                return [page.response async for page in pages]

            return collect()

        assert invoke(paginate) == [User("Ann")]
        assert names == ["Ann"]

    @pytest.mark.parametrize("wrapper", ["with_repeat", "with_concurrency"])
    def test_every_response_of_a_group_is_typed(self, invoke: Callable[..., Any], wrapper: str) -> None:
        """Test that each response of a multi-call wrapper has the declared type"""
        responses = invoke(lambda api: getattr(api.get_user, wrapper)(3)())

        assert [r.response for r in responses] == [User("Ann")] * 3


class TestEndpointDecidesTheType:
    """Tests that the annotation of the endpoint that is called decides what the response holds"""

    def test_untyped_endpoint_returns_the_object_of_the_rest_client(
        self, invoke: Callable[..., Any], mocker: MockerFixture, async_mode: bool
    ) -> None:
        """Test that a call to an untyped endpoint returns the REST client's response object itself"""
        returned: list[RestResponse] = []
        rest_client_class = AsyncRestClient if async_mode else RestClient
        original = rest_client_class._request

        if async_mode:

            async def record(*args: Any, **kwargs: Any) -> RestResponse:
                returned.append(await original(*args, **kwargs))
                return returned[-1]

        else:

            def record(*args: Any, **kwargs: Any) -> RestResponse:
                returned.append(original(*args, **kwargs))
                return returned[-1]

        mocker.patch.object(rest_client_class, "_request", autospec=True, side_effect=record)

        r = invoke(lambda api: api.get_untyped())

        assert r is returned[0]

    @pytest.mark.parametrize(
        ("func_name", "expected_response"),
        [
            ("nested_untyped", USER_DATA),
            ("nested_summary", Summary("Ann")),
            ("fallback_summary", Summary("Ann")),
        ],
    )
    def test_response_of_another_endpoint(
        self, invoke: Callable[..., Any], func_name: str, expected_response: Any
    ) -> None:
        """Test that a response a function body or a decorator took from another endpoint gets this endpoint's type,
        or none if the endpoint declares none
        """
        r = invoke(lambda api: getattr(api, func_name)())

        assert r.response == expected_response

    def test_outer_hook_sees_the_raw_data_of_a_nested_call(self, invoke: Callable[..., Any]) -> None:
        """Test that the hook of an endpoint receives raw data when the endpoint returns a typed response"""

        def call(api: UsersAPI) -> Any:
            result = api.nested_untyped()
            if not asyncio.iscoroutine(result):
                return api.seen

            async def finish() -> Any:
                await result
                return api.seen

            return finish()

        seen = invoke(call)

        assert seen[-1] == ("hook:nested_untyped", USER_DATA)


class TestSyncDecoratorsOnAsyncClient:
    """Tests for sync decorators that return something other than a coroutine on an async client"""

    @pytest.fixture
    def async_mode(self) -> bool:
        """These tests use an async client only"""
        return True

    @pytest.mark.parametrize("func_name", ["generated", "generated_untyped"])
    def test_async_generator_passes_through(self, invoke: Callable[..., Any], func_name: str) -> None:
        """Test that an async generator a decorator returns can be iterated"""

        def iterate(api: UsersAPI) -> Any:
            async def collect() -> list[Any]:
                return [r.response async for r in getattr(api, func_name)()]

            return collect()

        assert invoke(iterate) == [USER_DATA]

    @pytest.mark.parametrize("func_name", ["scheduled", "scheduled_untyped"])
    def test_task_passes_through(self, invoke: Callable[..., Any], func_name: str) -> None:
        """Test that a task a decorator returns reaches the caller as a task"""

        def schedule(api: UsersAPI) -> Any:
            async def wait() -> tuple[bool, Any]:
                task = getattr(api, func_name)()
                is_task = isinstance(task, asyncio.Task)
                return is_task, (await task).response

            return wait()

        assert invoke(schedule) == (True, USER_DATA)


class TestAsyncDecoratorOnAsyncClient:
    """Tests for a registered decorator that is an `async def` on an async client"""

    @pytest.fixture
    def async_mode(self) -> bool:
        """These tests use an async client only"""
        return True

    def test_response_is_typed(self, invoke: Callable[..., Any]) -> None:
        """Test that the response of a typed endpoint is converted when a registered decorator is an `async def`"""
        r = invoke(lambda api: api.awaited())

        assert r.response == User("Ann")


@pytest.mark.parametrize(
    "header",
    [
        pytest.param("from __future__ import annotations", id="future_annotations"),
        pytest.param(
            "",
            id="lazy_annotations",
            marks=pytest.mark.skipif(sys.version_info < (3, 14), reason="Lazy annotations require Python 3.14"),
        ),
    ],
)
class TestUnresolvableAnnotations:
    """Tests for endpoints whose annotations name something that doesn't exist at runtime"""

    @pytest.fixture
    def api_class(self, header: str) -> type[BaseAPI]:
        """An API class defined from source, in a module of its own"""
        namespace: dict[str, Any] = {"__name__": __name__, "User": User}
        exec(header + UNRESOLVABLE_API_SOURCE, namespace)
        return namespace["UnresolvableAPI"]

    def test_unresolvable_data_type_raises_when_the_data_is_read(
        self, invoke: Callable[..., Any], api_class: type[BaseAPI]
    ) -> None:
        """Test that the call succeeds, and that reading the data reports the annotation that can't be resolved"""
        r = invoke(lambda api: api.unresolved_return(), api_class=api_class)

        assert r.ok
        with pytest.raises(ResponseModelError, match=r"UnresolvableAPI\.unresolved_return: NameError.*`TYPE_CHECKING`"):
            r.response

    def test_unresolvable_annotation_that_declares_no_data_type_leaves_the_data_raw(
        self, invoke: Callable[..., Any], api_class: type[BaseAPI]
    ) -> None:
        """Test that an annotation that isn't `RestResponse[X]` and can't be resolved leaves the data as it is"""
        r = invoke(lambda api: api.unresolved_other(), api_class=api_class)

        assert r.response == USER_DATA

    def test_unresolvable_return_type_leaves_the_parameter_types_resolved(self, api_class: type[BaseAPI]) -> None:
        """Test that the endpoint model has real parameter types when only the return type can't be resolved"""
        model = api_class.unresolved_return.endpoint.model

        assert model.__dataclass_fields__["size"].type is int

    def test_unresolvable_parameter_type_leaves_the_data_typed(
        self, invoke: Callable[..., Any], api_class: type[BaseAPI]
    ) -> None:
        """Test that the response is converted when only a parameter type can't be resolved"""
        r = invoke(lambda api: api.unresolved_parameter(), api_class=api_class)

        assert r.response == User("Ann")


@pytest.mark.skipif(sys.version_info < (3, 12), reason="PEP 695 type parameters require Python 3.12")
@pytest.mark.parametrize(
    "header",
    [
        pytest.param("from __future__ import annotations", id="future_annotations"),
        pytest.param("", id="eager_annotations"),
    ],
)
class TestPep695GenericAPIClass:
    """Tests for an API class that declares its type variable with the PEP 695 syntax"""

    def test_response_is_the_type_the_accessed_class_binds(self, invoke: Callable[..., Any], header: str) -> None:
        """Test that the type variable of a PEP 695 API class is bound by the subclass, however it is annotated"""
        namespace: dict[str, Any] = {"__name__": __name__, "User": User}
        exec(header + PEP_695_API_SOURCE, namespace)

        r = invoke(lambda api: api.fetch(), api_class=namespace["UserResourceAPI"])

        assert r.response == User("Ann")
