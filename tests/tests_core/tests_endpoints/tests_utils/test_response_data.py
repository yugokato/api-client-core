"""Unit tests for core endpoints/utils/response_data.py"""

from __future__ import annotations

import copy
import json
import pickle
import sys
from collections.abc import Callable, Coroutine
from dataclasses import FrozenInstanceError, dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import TYPE_CHECKING, Annotated, Any, ClassVar, ForwardRef, Generic, Literal, NewType, TypeAlias, cast
from uuid import UUID

import httpx2
import pytest
from common_libs.clients.rest_client import RestResponse
from pytest_mock import MockerFixture

from api_client_core import BaseAPI, endpoint
from api_client_core.core.endpoints.utils import response_data as response_data_util
from api_client_core.core.endpoints.utils.response_data import (
    _MAX_REPORTED_ERRORS,
    DeclaredDataType,
    _declares_data_type,
    apply_declared_data_type,
    get_declared_data_type,
    get_raw_data,
    to_plain_response,
)
from api_client_core.core.types import ResponseModelError, TypedRestResponse

if sys.version_info >= (3, 12):
    from typing import TypedDict
else:
    from typing_extensions import TypedDict

if sys.version_info >= (3, 13):
    from typing import TypeVar
else:
    from typing_extensions import TypeVar

pytest.importorskip("pydantic")

from pydantic import BaseModel, ConfigDict, Field, Json, ValidationError
from pydantic.dataclasses import dataclass as pydantic_dataclass

if TYPE_CHECKING:
    # These names exist for type checkers only, so they can't be resolved at runtime
    import typing as undefined_module

    Undefined = int
    UndefinedAlias = Any
    UndefinedGeneric = list


ModelT = TypeVar("ModelT")
DefaultT = TypeVar("DefaultT", default=int)
ItemT = TypeVar("ItemT")
BoundItemT = TypeVar("BoundItemT", bound=BaseModel)
UserId = NewType("UserId", int)

AT = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
AT_JSON = "2026-01-02T03:04:05Z"
UNIQUE_ID = UUID("12345678-1234-5678-1234-567812345678")


class Color(Enum):
    RED = "red"


@dataclass
class User:
    name: str


@dataclass
class Counted:
    """A data type that counts how often data is converted into it"""

    conversions: ClassVar[list[None]] = []

    name: str

    def __post_init__(self) -> None:
        self.conversions.append(None)


@dataclass
class Event:
    name: str
    at: datetime


@dataclass
class Aliased:
    user_id: Annotated[int, Field(alias="user-id")]


@dataclass
class Page(Generic[ModelT]):
    items: list[ModelT]


@dataclass
class Unresolvable:
    value: Undefined


class Movie(TypedDict):
    title: str


class PydanticUser(BaseModel):
    name: str


class ModelPage(BaseModel, Generic[ItemT]):
    items: list[ItemT]


class BoundModelPage(BaseModel, Generic[BoundItemT]):
    items: list[BoundItemT]


class StrictModel(BaseModel):
    model_config = ConfigDict(strict=True)

    at: datetime
    color: Color
    uid: UUID
    point: tuple[int, int]
    tags: set[str]


class StrictJsonModel(BaseModel):
    model_config = ConfigDict(strict=True)

    at: datetime
    payload: Json[dict[str, int]]


@dataclass
class StrictEvent:
    __pydantic_config__ = ConfigDict(strict=True)

    name: str
    at: datetime


@pydantic_dataclass(config=ConfigDict(strict=True))
class StrictPydanticEvent:
    name: str
    at: datetime


class Plain:
    """A class Pydantic can't build a schema for"""


UserResponse: TypeAlias = RestResponse[User]


def returns_bare() -> RestResponse: ...
def returns_any_data() -> RestResponse[Any]: ...
def returns_any() -> Any: ...
def returns_nothing_declared(): ...  # type: ignore[no-untyped-def]
def returns_other() -> str:
    return ""


def returns_typed() -> RestResponse[User]: ...
def returns_list() -> RestResponse[list[User]]: ...
def returns_none_data() -> RestResponse[None]: ...
def returns_alias() -> UserResponse: ...
def returns_quoted() -> RestResponse[User]: ...
def returns_annotated() -> Annotated[RestResponse[User], "metadata"]: ...
def returns_coroutine() -> Coroutine[Any, Any, RestResponse[User]]:
    raise NotImplementedError


def returns_unresolved() -> RestResponse[Undefined]: ...
def returns_unresolved_quoted() -> RestResponse[Undefined]: ...
def returns_unresolved_any() -> RestResponse[undefined_module.Any]: ...
def returns_unresolved_alias() -> UndefinedAlias: ...
def returns_unresolved_generic() -> UndefinedGeneric[int]:
    raise NotImplementedError


def returns_invalid() -> RestResponse: ...


returns_quoted.__annotations__["return"] = "'RestResponse[User]'"
returns_unresolved_quoted.__annotations__["return"] = "'RestResponse[Undefined]'"
returns_invalid.__annotations__["return"] = "RestResponse[Annotated[int]]"


class PlainAPI(BaseAPI):
    pass


class CrudAPI(BaseAPI, Generic[ModelT]):
    @endpoint.get("/models")
    def fetch(self) -> RestResponse[ModelT]: ...


class UserCrudAPI(CrudAPI[User]):
    pass


class DefaultCrudAPI(BaseAPI, Generic[DefaultT]):
    @endpoint.get("/models")
    def fetch(self) -> RestResponse[DefaultT]: ...


class NestedModelAPI(BaseAPI):
    @dataclass
    class Item:
        name: str

    @endpoint.get("/items")
    def fetch(self) -> RestResponse[Item]: ...


class PageCrudAPI(BaseAPI, Generic[ModelT]):
    @endpoint.get("/pages")
    def fetch_page(self) -> RestResponse[ModelPage[ModelT]]: ...

    @endpoint.get("/pages")
    def fetch_nested_page(self) -> RestResponse[ModelPage[list[ModelT]]]: ...

    @endpoint.get("/pages")
    def fetch_bound_page(self) -> RestResponse[BoundModelPage]: ...


class UserPageCrudAPI(PageCrudAPI[PydanticUser]):
    pass


@pytest.fixture
def response_factory() -> Callable[..., RestResponse]:
    """Build a response of the REST client around a real httpx2 response"""

    def create(data: Any = None, *, status_code: int = 200, is_stream: bool = False) -> RestResponse:
        request = httpx2.Request("GET", "https://example.com/api/users")
        request.request_id = "test-request-id"
        content = json.dumps(data).encode()
        response = httpx2.Response(
            status_code, content=content, request=request, headers={"content-type": "application/json"}
        )
        response.is_stream = is_stream
        response.elapsed = timedelta(seconds=0.1)
        return RestResponse(response)

    return create


def function_name(value: Any) -> str | None:
    """Name a parametrized function in a test ID, since its default representation differs between processes"""
    return getattr(value, "__name__", None)


def convert(data_type: Any, data: Any) -> Any:
    """Convert data into a type, with the content a real response would have for it"""
    return DeclaredDataType(data_type).convert(data, json.dumps(data).encode())


class TestDeclaredDataType:
    """Tests for api_client_core.core.endpoints.utils.response_data.DeclaredDataType"""

    @pytest.mark.parametrize(
        ("data_type", "data", "expected"),
        [
            (str, "a", "a"),
            (int, 1, 1),
            (list[int], [1, 2], [1, 2]),
            (dict[str, int], {"a": 1}, {"a": 1}),
            (int | None, None, None),
            (Literal["a", "b"], "b", "b"),
            (Color, "red", Color.RED),
            (UserId, 5, 5),
            (User, {"name": "Ann", "age": 30}, User("Ann")),
            (list[User], [{"name": "Ann"}], [User("Ann")]),
            (Page[User], {"items": [{"name": "Ann"}]}, Page([User("Ann")])),
            (Event, {"name": "x", "at": "2026-01-01T00:00:00"}, Event("x", datetime(2026, 1, 1))),
            (Aliased, {"user-id": 1}, Aliased(1)),
            (Movie, {"title": "A", "extra": 1}, {"title": "A"}),
            (PydanticUser, {"name": "Ann"}, PydanticUser(name="Ann")),
            pytest.param(
                StrictModel,
                {"at": AT_JSON, "color": "red", "uid": str(UNIQUE_ID), "point": [1, 2], "tags": ["a"]},
                StrictModel(at=AT, color=Color.RED, uid=UNIQUE_ID, point=(1, 2), tags={"a"}),
                id="strict_model",
            ),
            pytest.param(
                StrictEvent,
                {"name": "launch", "at": AT_JSON},
                StrictEvent("launch", AT),
                id="strict_dataclass",
            ),
            pytest.param(
                StrictPydanticEvent,
                {"name": "launch", "at": AT_JSON},
                # mypy can't see the `__init__` Pydantic gives a dataclass
                cast(Any, StrictPydanticEvent)("launch", AT),
                id="strict_pydantic_dataclass",
            ),
        ],
    )
    def test_converts_the_data_into_the_declared_type(self, data_type: Any, data: Any, expected: Any) -> None:
        """Test that data with the declared shape is converted, extra keys are ignored, and a strict type
        accepts the values JSON has for it"""
        converted = convert(data_type, data)

        assert converted == expected
        assert type(converted) is type(expected)

    @pytest.mark.parametrize(
        ("data_type", "data", "path"),
        [
            (str, 1, r"^response: "),
            (list[int], [1, "x"], r"^response\[1\]: "),
            (dict[str, int], {"a": "x"}, r"^response\.a: "),
            (dict[str, int], {"a-b": "x"}, r"^response\['a-b'\]: "),
            (User, {}, r"^response\.name: "),
            (Page[User], {"items": [{"name": 1}]}, r"^response\.items\[0\]\.name: "),
            (PydanticUser, {"name": 1}, r"^response\.name: "),
            (StrictEvent, {"name": 1, "at": AT_JSON}, r"^response\.name: "),
        ],
    )
    def test_reports_where_the_data_differs(self, data_type: Any, data: Any, path: str) -> None:
        """Test that a mismatch raises an error that names the path, with the Pydantic error as its cause"""
        with pytest.raises(ResponseModelError, match=path) as exc_info:
            convert(data_type, data)

        assert isinstance(exc_info.value.__cause__, ValidationError)

    def test_reports_a_limited_number_of_errors(self) -> None:
        """Test that a long list of mismatches is cut, and the rest is counted"""
        num_extra = 3

        with pytest.raises(ResponseModelError) as exc_info:
            convert(list[int], ["x"] * (_MAX_REPORTED_ERRORS + num_extra))

        lines = str(exc_info.value).splitlines()
        assert len(lines) == _MAX_REPORTED_ERRORS + 1
        assert lines[-1] == f"and {num_extra} more"

    @pytest.mark.parametrize(
        ("data_type", "data", "content", "expected"),
        [
            (str, "hello", b"hello", "hello"),
            (dict[str, int], {"a": 1}, b'\xef\xbb\xbf{"a": 1}', {"a": 1}),
        ],
        ids=["text", "json_with_bom"],
    )
    def test_content_that_is_not_json_is_validated_as_the_decoded_data(
        self, data_type: Any, data: Any, content: bytes, expected: Any
    ) -> None:
        """Test that content Pydantic can't parse as JSON falls back to the data the REST client decoded"""
        assert DeclaredDataType(data_type).convert(data, content) == expected

    def test_text_that_does_not_match_reports_the_data_error(self) -> None:
        """Test that text of the wrong type reports the mismatch, not that the content is invalid JSON"""
        with pytest.raises(ResponseModelError, match=r"^response: Input should be a valid integer"):
            DeclaredDataType(int).convert("hello", b"hello")

    def test_invalid_nested_json_is_not_validated_as_the_decoded_data(self) -> None:
        """Test that a field holding invalid JSON is the only error, without a second pass over the data"""
        with pytest.raises(ResponseModelError) as exc_info:
            convert(StrictJsonModel, {"at": AT_JSON, "payload": "x"})

        lines = str(exc_info.value).splitlines()
        assert len(lines) == 1
        assert lines[0].startswith("response.payload: ")

    @pytest.mark.parametrize("data_type", [Plain, Unresolvable])
    def test_type_that_cannot_be_converted_into_is_reported(self, data_type: type) -> None:
        """Test that a type Pydantic can't use raises the conversion error instead of Pydantic's own"""
        with pytest.raises(ResponseModelError, match="can't convert the data into"):
            convert(data_type, {"value": 1})

    @pytest.mark.parametrize(
        ("data_type", "expected"),
        [(type(None), None), (User | None, None), (str | None, "")],
    )
    def test_data_that_does_not_match_is_none_when_there_is_no_content(self, data_type: Any, expected: Any) -> None:
        """Test that a response without content satisfies `None`, but only if the data itself doesn't match"""
        assert DeclaredDataType(data_type).convert("", b"") == expected

    def test_json_empty_string_is_not_none(self) -> None:
        """Test that a response whose content is an empty JSON string doesn't satisfy `None`"""
        with pytest.raises(ResponseModelError):
            DeclaredDataType(type(None)).convert("", b'""')

    def test_missing_pydantic_gives_the_install_hint(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test that converting without Pydantic installed says how to install it"""
        monkeypatch.setitem(sys.modules, "pydantic", None)

        with pytest.raises(ResponseModelError, match=r"api-client-core\[pydantic\]"):
            convert(User, {"name": "Ann"})


class TestGetDeclaredDataType:
    """Tests for api_client_core.core.endpoints.utils.response_data.get_declared_data_type()"""

    @pytest.mark.parametrize(
        ("func", "data_type"),
        [
            (returns_typed, User),
            (returns_list, list[User]),
            (returns_none_data, type(None)),
            (returns_alias, User),
            (returns_quoted, User),
        ],
        ids=function_name,
    )
    def test_returns_the_declared_data_type(self, func: Callable[..., Any], data_type: Any) -> None:
        """Test that `RestResponse[X]`, written directly or through an alias, declares `X`"""
        declared_data_type = get_declared_data_type(func, PlainAPI)

        assert declared_data_type is not None
        assert declared_data_type.data_type == data_type

    @pytest.mark.parametrize(
        "func",
        [
            returns_bare,
            returns_any_data,
            returns_any,
            returns_nothing_declared,
            returns_other,
            returns_annotated,
            returns_coroutine,
        ],
        ids=function_name,
    )
    def test_returns_none_when_no_data_type_is_declared(self, func: Callable[..., Any]) -> None:
        """Test that an annotation that isn't `RestResponse[X]` leaves the endpoint untyped"""
        assert get_declared_data_type(func, PlainAPI) is None

    @pytest.mark.parametrize(
        "func",
        [returns_unresolved, returns_unresolved_quoted, returns_unresolved_any],
        ids=function_name,
    )
    def test_unresolvable_data_type_raises_when_the_data_is_converted(self, func: Callable[..., Any]) -> None:
        """Test that a `RestResponse[X]` whose `X` can't be resolved reports it, naming the function and the fix"""
        declared_data_type = get_declared_data_type(func, PlainAPI)

        assert declared_data_type is not None
        with pytest.raises(ResponseModelError, match=rf"{func.__name__}: NameError.*`TYPE_CHECKING`"):
            declared_data_type.convert({"name": "Ann"}, b'{"name": "Ann"}')

    def test_data_type_that_fails_to_resolve_for_another_reason_does_not_blame_the_import(self) -> None:
        """Test that the advice to import the type at runtime is only given for a name that is not defined"""
        declared_data_type = get_declared_data_type(returns_invalid, PlainAPI)

        assert declared_data_type is not None
        with pytest.raises(ResponseModelError, match=r"returns_invalid: TypeError") as exc_info:
            declared_data_type.convert({"name": "Ann"}, b'{"name": "Ann"}')
        assert "TYPE_CHECKING" not in str(exc_info.value)

    @pytest.mark.parametrize("func", [returns_unresolved_alias, returns_unresolved_generic], ids=function_name)
    def test_unresolvable_annotation_that_declares_no_data_type_is_reported_once(
        self, mocker: MockerFixture, func: Callable[..., Any]
    ) -> None:
        """Test that an annotation that isn't `RestResponse[X]` and names something undefined leaves the endpoint
        untyped, and is logged without being resolved again
        """
        mock_log = mocker.patch.object(response_data_util, "logger")

        assert get_declared_data_type(func, PlainAPI) is None
        assert get_declared_data_type(func, PlainAPI) is None

        mock_log.warning.assert_called_once()
        assert func.__name__ in mock_log.warning.call_args.args[0]

    @pytest.mark.parametrize(
        ("api_class", "base_class", "data_type"),
        [
            (UserCrudAPI, CrudAPI, User),
            (DefaultCrudAPI, DefaultCrudAPI, int),
        ],
    )
    def test_generic_api_class_uses_what_the_accessed_class_binds(
        self, api_class: type[BaseAPI], base_class: type[BaseAPI], data_type: Any
    ) -> None:
        """Test that a type variable stands for what the accessed class binds, or for its default"""
        declared_data_type = get_declared_data_type(vars(base_class)["fetch"].original_func, api_class)

        assert declared_data_type is not None
        assert declared_data_type.data_type is data_type

    @pytest.mark.parametrize(
        ("func_name", "data_type"),
        [
            ("fetch_page", ModelPage[PydanticUser]),
            ("fetch_nested_page", ModelPage[list[PydanticUser]]),
            ("fetch_bound_page", BoundModelPage),
        ],
    )
    def test_generic_pydantic_model_is_parametrized_by_what_the_accessed_class_binds(
        self, func_name: str, data_type: Any
    ) -> None:
        """Test that a Pydantic generic model gets what the accessed class binds, and that one written without
        arguments for a type variable the class doesn't bind stays as it is
        """
        func = vars(PageCrudAPI)[func_name].original_func

        declared_data_type = get_declared_data_type(func, UserPageCrudAPI)

        assert declared_data_type is not None
        assert declared_data_type.data_type is data_type

    def test_unbound_type_var_declares_no_data_type(self) -> None:
        """Test that a generic API class used without a type argument has untyped endpoints"""
        assert get_declared_data_type(vars(CrudAPI)["fetch"].original_func, CrudAPI) is None

    def test_resolves_names_defined_in_the_api_class(self) -> None:
        """Test that a data type may be a class defined inside the API class"""
        declared_data_type = get_declared_data_type(vars(NestedModelAPI)["fetch"].original_func, NestedModelAPI)

        assert declared_data_type is not None
        assert declared_data_type.data_type is NestedModelAPI.Item


class TestDeclaresDataType:
    """Tests for api_client_core.core.endpoints.utils.response_data._declares_data_type()"""

    @pytest.mark.parametrize(
        ("annotation", "expected"),
        [
            ("RestResponse[Undefined]", True),
            ("'RestResponse[Undefined]'", True),
            ("  RestResponse[Undefined]", True),
            ("common_libs.RestResponse[Undefined]", True),
            (ForwardRef("RestResponse[Undefined]"), True),
            (RestResponse[User], True),
            ("RestResponse", False),
            ("Undefined", False),
            ("Other[RestResponse]", False),
            ("Coroutine[Any, Any, RestResponse[Undefined]]", False),
            ("RestResponse[Undefined] | None", False),
            ("RestResponse[", False),
            ("5", False),
            (RestResponse, False),
            (None, False),
        ],
    )
    def test_reads_whether_the_annotation_is_a_subscript_of_the_response(self, annotation: Any, expected: bool) -> None:
        """Test that only an annotation that is `RestResponse[...]` as written, quoted or not, declares a data type"""
        assert _declares_data_type(annotation) is expected


class TestApplyDeclaredDataType:
    """Tests for api_client_core.core.endpoints.utils.response_data.apply_declared_data_type()"""

    def test_converts_the_data_on_read(self, response_factory: Callable[..., RestResponse]) -> None:
        """Test that a typed response is still a `RestResponse` whose `response` is the declared type"""
        r = apply_declared_data_type(response_factory({"name": "Ann"}), DeclaredDataType(User))

        assert type(r) is TypedRestResponse
        assert isinstance(r, RestResponse)
        assert r.response == User("Ann")

    def test_converts_once_and_only_when_read(self, response_factory: Callable[..., RestResponse]) -> None:
        """Test that nothing converts until `response` is read, and that the converted data is kept"""
        Counted.conversions.clear()
        r = apply_declared_data_type(response_factory({"name": "Ann"}), DeclaredDataType(Counted))
        assert Counted.conversions == [], "The data was converted before it was read"

        first, second = r.response, r.response

        assert first is second
        assert len(Counted.conversions) == 1, "The data was converted more than once"

    def test_mismatch_is_raised_on_each_read(self, response_factory: Callable[..., RestResponse]) -> None:
        """Test that data that doesn't match fails when read, not when the response is built"""
        r = apply_declared_data_type(response_factory({"name": 1}), DeclaredDataType(User))

        for _ in range(2):
            with pytest.raises(ResponseModelError, match=r"^GET /api/users \(200\): response\.name: "):
                _ = r.response

    def test_mismatch_names_the_call_and_keeps_the_validation_error_as_its_cause(
        self, response_factory: Callable[..., RestResponse]
    ) -> None:
        """Test that the error says which call it is about, and that the Pydantic error stays available"""
        r = apply_declared_data_type(response_factory({"name": 1}), DeclaredDataType(User))

        with pytest.raises(ResponseModelError, match=r"^GET /api/users \(200\): ") as exc_info:
            _ = r.response

        assert exc_info.value.__cause__ is not None, "The Pydantic validation error was dropped"
        assert type(exc_info.value.__cause__).__name__ == "ValidationError"

    @pytest.mark.parametrize(("status_code", "is_stream"), [(404, False), (500, False), (404, True)])
    def test_failed_response_keeps_the_raw_data(
        self, response_factory: Callable[..., RestResponse], status_code: int, is_stream: bool
    ) -> None:
        """Test that a failed call exposes the error data as it was received"""
        plain = response_factory({"detail": "not found"}, status_code=status_code, is_stream=is_stream)

        r = apply_declared_data_type(plain, DeclaredDataType(User))

        assert r.response == {"detail": "not found"}

    def test_successful_stream_has_no_data(self, response_factory: Callable[..., RestResponse]) -> None:
        """Test that a successful streaming response keeps its empty `response`"""
        r = apply_declared_data_type(response_factory({"name": "Ann"}, is_stream=True), DeclaredDataType(User))

        assert r.response is None

    def test_replaces_the_type_of_a_typed_response(self, response_factory: Callable[..., RestResponse]) -> None:
        """Test that the type of the endpoint returning a response wins over the one it already had"""
        typed = apply_declared_data_type(response_factory({"name": "Ann"}), DeclaredDataType(User))

        r = apply_declared_data_type(typed, DeclaredDataType(dict[str, str]))

        assert r.response == {"name": "Ann"}
        assert typed.response == User("Ann")

    @pytest.mark.parametrize("kind", ["subclass", "mock", "other"])
    def test_leaves_anything_but_a_client_response_untouched(
        self, response_factory: Callable[..., RestResponse], mocker: MockerFixture, kind: str
    ) -> None:
        """Test that a subclass, a spec'd test double, or another value is returned as it is"""

        class CustomResponse(RestResponse):
            pass

        candidates = {
            "subclass": CustomResponse(response_factory({"name": "Ann"})._response),
            "mock": mocker.MagicMock(spec=RestResponse),
            "other": {"name": "Ann"},
        }
        result = candidates[kind]

        assert apply_declared_data_type(result, DeclaredDataType(User)) is result


class TestTypedResponse:
    """Tests for the response returned for a declared data type"""

    @pytest.fixture
    def mismatched(self, response_factory: Callable[..., RestResponse]) -> tuple[RestResponse, RestResponse]:
        """A plain response and its typed version, whose data doesn't match the declared type"""
        plain = response_factory("text")
        return plain, apply_declared_data_type(plain, DeclaredDataType(User))

    def test_repr_uses_the_raw_data(self, mismatched: tuple[RestResponse, RestResponse]) -> None:
        """Test that printing works on data that can't be converted"""
        plain, typed = mismatched

        assert repr(typed) == repr(plain)

    def test_response_cannot_be_assigned(self, mismatched: tuple[RestResponse, RestResponse]) -> None:
        """Test that a typed response stays frozen"""
        _, typed = mismatched

        with pytest.raises(FrozenInstanceError):
            typed.response = None

    @pytest.mark.parametrize(
        "duplicate",
        [copy.copy, copy.deepcopy, lambda r: pickle.loads(pickle.dumps(r))],
        ids=["copy", "deepcopy", "pickle"],
    )
    def test_duplicates_keep_the_declared_type(
        self, response_factory: Callable[..., RestResponse], duplicate: Callable[[RestResponse], RestResponse]
    ) -> None:
        """Test that `copy`, `deepcopy`, and `pickle` give a response that converts like the original"""
        typed = apply_declared_data_type(response_factory({"name": "Ann"}), DeclaredDataType(User))
        assert typed.response == User("Ann")

        duplicated = duplicate(typed)

        assert duplicated is not typed
        assert duplicated.response == User("Ann")
        assert get_raw_data(duplicated) == get_raw_data(typed)

    def test_replaced_response_behaves_as_plain(self, response_factory: Callable[..., RestResponse]) -> None:
        """Test that a response rebuilt by `dataclasses.replace()` holds the raw data"""
        typed = apply_declared_data_type(response_factory({"name": "Ann"}), DeclaredDataType(User))

        rebuilt = replace(typed, _response=typed._response)

        assert rebuilt.response == {"name": "Ann"}


class TestRawDataHelpers:
    """Tests for get_raw_data() and to_plain_response()"""

    @pytest.mark.parametrize("typed", [False, True], ids=["plain", "typed"])
    def test_get_raw_data_never_converts(self, response_factory: Callable[..., RestResponse], typed: bool) -> None:
        """Test that the raw data is returned for a plain and for a typed response"""
        r = response_factory({"name": 1})
        if typed:
            r = apply_declared_data_type(r, DeclaredDataType(User))

        assert get_raw_data(r) == {"name": 1}

    def test_to_plain_response_returns_a_plain_response_as_is(
        self, response_factory: Callable[..., RestResponse]
    ) -> None:
        """Test that a response without a declared type is not rebuilt"""
        plain = response_factory({"name": "Ann"})

        assert to_plain_response(plain) is plain

    def test_to_plain_response_removes_the_declared_type(self, response_factory: Callable[..., RestResponse]) -> None:
        """Test that a typed response becomes a plain one holding the raw data"""
        typed = apply_declared_data_type(response_factory({"name": "Ann"}), DeclaredDataType(User))

        r = to_plain_response(typed)

        assert type(r) is RestResponse
        assert r.response == {"name": "Ann"}
