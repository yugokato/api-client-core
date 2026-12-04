"""The data type an endpoint declares with `RestResponse[...]`, and giving a response that type."""

from __future__ import annotations

import ast
from collections.abc import Callable, Mapping
from functools import cache
from types import ModuleType
from typing import TYPE_CHECKING, Any, ForwardRef, Generic, TypeVar, get_args, get_origin

from common_libs.logging import get_logger

from ...types import ResponseModelError, RestResponse, TypedRestResponse
from . import param_type as param_type_util

if TYPE_CHECKING:
    from pydantic import TypeAdapter, ValidationError

__all__ = [
    "DeclaredDataType",
    "apply_declared_data_type",
    "get_declared_data_type",
    "get_raw_data",
    "to_plain_response",
]

logger = get_logger(__name__)

_RAW_DATA = "_raw_data"
_CONVERTED_DATA = "_converted_data"
_DECLARED_DATA_TYPE = "_declared_data_type"
_PRIVATE_STATE = (_RAW_DATA, _CONVERTED_DATA, _DECLARED_DATA_TYPE)
_MAX_REPORTED_ERRORS = 5


class DeclaredDataType:
    """The data type an endpoint declares, and the conversion of response data into it"""

    def __init__(self, data_type: Any) -> None:
        """Initialize the declared data type

        :param data_type: The type declared with `RestResponse[...]`
        """
        self.data_type = data_type
        self._adapter: TypeAdapter[Any] | None = None

    def read(self, response: TypedRestResponse) -> Any:
        """Return the data of a response in the declared type, converting it on first read and then keeping it

        :param response: A response that declares this type
        """
        state = response.__dict__
        if _CONVERTED_DATA in state:
            return state[_CONVERTED_DATA]
        # A failed call keeps its error data, and a stream has no data to convert
        if not response.ok or response.is_stream:
            return state[_RAW_DATA]
        try:
            converted = self.convert(state[_RAW_DATA], response._response.content)
        except ResponseModelError as e:
            call = f"{response.request.method} {response.request.url.path} ({response.status_code})"
            raise ResponseModelError(f"{call}: {e}") from e.__cause__
        state[_CONVERTED_DATA] = converted
        return converted

    def convert(self, data: Any, content: bytes) -> Any:
        """Convert response data into the declared type, using Pydantic

        :param data: The data as the REST client decoded it. It is validated instead of the content when Pydantic
                     can't parse the content as JSON
        :param content: The undecoded response content, validated as JSON. This is what lets a strict type accept JSON
                        values, such as an ISO 8601 string for a `datetime`. A response without content counts as
                        `None` if the data itself doesn't match
        """
        pydantic = _import_pydantic()
        try:
            if self._adapter is None:
                self._adapter = pydantic.TypeAdapter(self.data_type)
            return self._validate(self._adapter, data, content, pydantic.ValidationError)
        except pydantic.ValidationError as e:
            raise ResponseModelError(_format_errors(e)) from e
        except Exception as e:
            raise ResponseModelError(
                f"response: can't convert the data into {self.data_type}: {type(e).__name__}: {e}"
            ) from e

    @staticmethod
    def _validate(adapter: TypeAdapter[Any], data: Any, content: bytes, validation_error: type[ValidationError]) -> Any:
        try:
            return adapter.validate_json(content)
        except validation_error as e:
            if not _is_not_json(e):
                raise
        # Content Pydantic can't parse as JSON is validated as the data the REST client decoded
        try:
            return adapter.validate_python(data)
        except validation_error:
            if content:
                raise
            return adapter.validate_python(None)


@cache
def get_declared_data_type(func: Callable[..., Any], api_class: type) -> DeclaredDataType | None:
    """Return the data type an endpoint function declares for an API class, or `None` if it declares none.

    A declaration that can't be resolved leaves the endpoint untyped and logs a warning. It is only an exception when
    the annotation is a subscript of `RestResponse`, since that endpoint is meant to be typed. Then reading `response`
    raises `ResponseModelError` instead. This function never raises.

    :param func: Original API function
    :param api_class: API class the endpoint is accessed through, which may bind the type variables of a base class
    """
    try:
        data_type = _resolve_data_type(func, api_class)
    except Exception as e:
        name = f"{api_class.__name__}.{func.__name__}"
        if _declares_data_type(param_type_util.get_raw_annotations(func).get("return")):
            message = f"response: can't resolve the return annotation of {name}: {type(e).__name__}: {e}"
            if isinstance(e, NameError):
                message += ". Import the type at runtime, not only under `TYPE_CHECKING`"
            return _UnresolvableDataType(message)
        logger.warning(
            f"[{name}]: Failed to resolve the return annotation: {type(e).__name__}: {e}. "
            "The response data will stay as it is"
        )
        return None
    return None if data_type is Any else DeclaredDataType(data_type)


def apply_declared_data_type(result: Any, declared_data_type: DeclaredDataType) -> Any:
    """Give the result of an endpoint call the data type its endpoint declares.

    Only a response of the REST client is affected. A subclass of it, a test double, or anything else is returned
    untouched. A response that already has another declared data type loses it.

    :param result: What the call returned
    :param declared_data_type: The data type the endpoint declares
    """
    if type(result) not in (RestResponse, TypedRestResponse):
        return result
    state = dict(to_plain_response(result).__dict__)
    state[_RAW_DATA] = state.pop("response")
    state[_DECLARED_DATA_TYPE] = declared_data_type
    return _new_response(TypedRestResponse, state)


def to_plain_response(response: RestResponse) -> RestResponse:
    """Return a response without a declared data type. A response that has none is returned as it is.

    :param response: Response of an API call
    """
    if type(response) is not TypedRestResponse:
        return response
    state = {name: value for name, value in response.__dict__.items() if name not in _PRIVATE_STATE}
    state["response"] = response.__dict__[_RAW_DATA]
    return _new_response(RestResponse, state)


def get_raw_data(response: RestResponse) -> Any:
    """Return a response's data as the REST client decoded it, without converting it to a declared type.

    :param response: Response of an API call
    """
    if type(response) is TypedRestResponse:
        return response.__dict__[_RAW_DATA]
    return response.response


class _UnresolvableDataType(DeclaredDataType):
    """The data type of an endpoint that declares one that can't be resolved. Reading the data reports why."""

    def __init__(self, message: str) -> None:
        """Initialize the unresolvable data type

        :param message: The `ResponseModelError` message that reading the data raises
        """
        super().__init__(Any)
        self._message = message

    def convert(self, data: Any, content: bytes) -> Any:
        """Raise the error of the declaration that couldn't be resolved

        :param data: The data as the REST client decoded it
        :param content: The undecoded response content
        """
        raise ResponseModelError(self._message)


def _import_pydantic() -> ModuleType:
    # Pydantic is optional and slow to import, so only the conversion of a typed response loads it
    try:
        import pydantic
    except ImportError as e:
        raise ResponseModelError(
            "response: typed response data needs Pydantic. Install it with `api-client-core[pydantic]` dependency extra"
        ) from e
    return pydantic


def _format_errors(error: ValidationError) -> str:
    """Describe where the data differs from the declared type, one line per error"""
    errors = error.errors(include_url=False, include_context=False, include_input=False)
    lines = [f"{_format_path(e['loc'])}: {e['msg']}" for e in errors[:_MAX_REPORTED_ERRORS]]
    if len(errors) > _MAX_REPORTED_ERRORS:
        lines.append(f"and {len(errors) - _MAX_REPORTED_ERRORS} more")
    return "\n".join(lines)


def _format_path(location: tuple[int | str, ...]) -> str:
    path = "response"
    for part in location:
        if isinstance(part, int):
            path += f"[{part}]"
        elif part.isidentifier():
            path += f".{part}"
        else:
            path += f"[{part!r}]"
    return path


def _is_not_json(error: ValidationError) -> bool:
    """Return whether validation failed because Pydantic can't parse the content as JSON at all

    :param error: The error of validating the content as JSON
    """
    return any(e["type"] == "json_invalid" and not e["loc"] for e in error.errors())


def _declares_data_type(annotation: Any) -> bool:
    """Return whether a return annotation, as it was written, is a subscript of `RestResponse`.

    The text of an annotation that isn't evaluated yet is read without resolving any name in it.

    :param annotation: A raw return annotation
    """
    if isinstance(annotation, ForwardRef):
        annotation = annotation.__forward_arg__
    if not isinstance(annotation, str):
        return get_origin(annotation) is RestResponse
    try:
        node = ast.parse(annotation.strip(), mode="eval").body
    except SyntaxError:
        return False
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return _declares_data_type(node.value)
    return isinstance(node, ast.Subscript) and ast.unparse(node.value).rpartition(".")[2] == RestResponse.__name__


def _resolve_data_type(func: Callable[..., Any], api_class: type) -> Any:
    """Return the data type a function's return annotation declares, or `Any` if it declares none"""
    annotations = param_type_util.get_raw_annotations(func)
    if "return" not in annotations:
        return Any
    defining_class = next(
        (klass for klass in api_class.__mro__ if _defines_endpoint(klass, func)),
        api_class,
    )
    # A PEP 695 class keeps its type parameters outside its namespace, and the class body still shadows them
    type_params = {param.__name__: param for param in getattr(defining_class, "__type_params__", ())}
    resolved = param_type_util.resolve_annotations(
        func, {"return": annotations["return"]}, type_params | vars(defining_class)
    )
    annotation = resolved["return"]
    if get_origin(annotation) is not RestResponse:
        return Any
    bindings = _get_type_var_bindings(api_class).get(defining_class, {})
    return _substitute_type_vars(get_args(annotation)[0], bindings)


def _defines_endpoint(klass: type, func: Callable[..., Any]) -> bool:
    return getattr(vars(klass).get(func.__name__), "original_func", None) is func


def _get_type_var_bindings(cls: type) -> dict[type, dict[Any, Any]]:
    """Return what the type variables of each class in a class hierarchy stand for, as seen from one class"""
    bindings: dict[type, dict[Any, Any]] = {}
    for klass in cls.__mro__:
        own = bindings.setdefault(klass, {})
        for base in vars(klass).get("__orig_bases__", ()):
            origin = get_origin(base)
            if origin is None or origin is Generic:
                continue
            values = [_substitute_type_vars(arg, own) for arg in get_args(base)]
            parameters = getattr(origin, "__parameters__", ())
            bindings.setdefault(origin, {}).update(zip(parameters, values, strict=False))
    return bindings


def _substitute_type_vars(tp: Any, bindings: Mapping[Any, Any]) -> Any:
    """Replace the type variables in a type with what they stand for. An unbound one stands for its PEP 696 default,
    or `Any`.

    A class is only subscripted when one of its parameters is bound, so a generic class written without arguments
    stays as it is. A Pydantic generic model written with the type variable it is declared over can't be told apart
    from that, so it is bound when the API class binds the same variable.

    :param tp: The type to substitute in
    :param bindings: What the type variables stand for
    """
    if isinstance(tp, TypeVar):
        if tp in bindings:
            return bindings[tp]
        has_default = getattr(tp, "has_default", None)
        if has_default is None or not has_default():
            return Any
        return _substitute_type_vars(getattr(tp, "__default__"), bindings)
    parameters = _get_type_parameters(tp)
    if not parameters or (isinstance(tp, type) and not any(parameter in bindings for parameter in parameters)):
        return tp
    return tp[tuple(_substitute_type_vars(parameter, bindings) for parameter in parameters)]


def _get_type_parameters(tp: Any) -> tuple[Any, ...]:
    """Return the type variables a type is still parametrized by, or an empty tuple if there are none

    :param tp: The type to inspect
    """
    # A Pydantic generic model keeps them in its metadata, since its `__parameters__` is empty once another type
    # variable parametrizes it
    metadata = getattr(tp, "__pydantic_generic_metadata__", None)
    if metadata is not None:
        return tuple(metadata["parameters"])
    return tuple(getattr(tp, "__parameters__", None) or ())


def _new_response(response_class: type, state: dict[str, Any]) -> Any:
    """Create a response from its attributes, without processing the underlying HTTP response again"""
    response: Any = object.__new__(response_class)
    response.__dict__.update(state)
    return response
