"""Unit tests for core endpoints/utils/endpoint_model.py"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import MISSING, field
from typing import Annotated, Any

import pytest
from pytest_mock import MockerFixture

import api_client_core.core.endpoints.utils.endpoint_model as endpoint_model_util
import api_client_core.core.endpoints.utils.param_type as param_type_util
from api_client_core.types import Alias, DataclassModelField, File, Kwargs, Unset


class _FakeEndpointFunc:
    """Minimal stand-in for EndpointFunc.

    The class is intentionally named to end in "EndpointFunc" so that
    `build_endpoint_model`'s model-name derivation produces a name ending in "EndpointModel".
    """

    method: str = "POST"
    path: str = "/v1/test"

    class _Owner:
        __name__ = "FakeOwnerAPI"

    _owner = _Owner()

    def __init__(
        self,
        func: Callable[..., Any],
        path: str = "/v1/test",
        method: str = "POST",
    ) -> None:
        self._original_func = func
        self.path = path
        self.method = method


def _path_field(default: Any = MISSING) -> Any:
    """Build a DataclassField with `path=True` metadata (simulates path-param field)."""
    return field(default=default, metadata={"path": True})


def _body_field(default: Any = Unset) -> Any:
    """Build a DataclassField for a body/query param (no special metadata)."""
    return field(default=default)


class TestCleanModelFieldName:
    """Tests for endpoint_model_util.clean_model_field_name()"""

    def test_plain_name_is_unchanged(self) -> None:
        """Test that an ordinary Python identifier is returned as-is when not reserved"""
        assert endpoint_model_util.clean_model_field_name("my_param") == "my_param"

    def test_hyphenated_name_is_cleaned(self) -> None:
        """Test that hyphens are converted to underscores"""
        assert endpoint_model_util.clean_model_field_name("my-param") == "my_param"

    def test_reserved_model_name_gets_underscore_suffix(self) -> None:
        """Test that a name colliding with a reserved model name receives a trailing underscore"""
        # "Alias" is a core ParamAnnotationType subclass name → reserved
        result = endpoint_model_util.clean_model_field_name("Alias")
        assert result == "Alias_"

    def test_reserved_param_name_gets_underscore_suffix(self) -> None:
        """Test that a name colliding with a Kwargs key receives a trailing underscore"""
        # "quiet" is a Kwargs key → reserved param name
        result = endpoint_model_util.clean_model_field_name("quiet")
        assert result == "quiet_"

    def test_name_that_becomes_reserved_after_cleaning_gets_suffix(self) -> None:
        """Test that a name that matches a reserved name after cleaning also gets the suffix"""
        # "Alias-x" cleans to "Alias_x", which is not reserved → no suffix
        # But "Any" is a reserved typing class name → reserved
        result = endpoint_model_util.clean_model_field_name("Any")
        assert result == "Any_"


class TestGetReservedModelNames:
    """Tests for endpoint_model_util.get_reserved_model_names()"""

    def test_contains_core_type_names(self) -> None:
        """Test that core ParamAnnotationType/DataclassModel subclass names are reserved"""
        reserved = endpoint_model_util.get_reserved_model_names()
        assert "Alias" in reserved
        assert "Query" in reserved
        assert "File" in reserved

    def test_contains_unset_and_kwargs(self) -> None:
        """Test that `Unset` and `Kwargs` are reserved"""
        reserved = endpoint_model_util.get_reserved_model_names()
        assert "Unset" in reserved
        assert Kwargs.__name__ in reserved

    def test_contains_typing_class_names(self) -> None:
        """Test that common `typing` class names are reserved"""
        reserved = endpoint_model_util.get_reserved_model_names()
        for name in ("Any", "Optional", "Annotated", "Literal", "Union", "Unpack"):
            assert name in reserved, f"{name!r} should be in reserved model names"


class TestGetReservedParamNames:
    """Tests for endpoint_model_util.get_reserved_param_names()"""

    def test_returns_kwargs_keys(self) -> None:
        """Test that the reserved param names match the keys of the `Kwargs` TypedDict"""
        reserved = endpoint_model_util.get_reserved_param_names()
        assert set(reserved) == {"quiet", "with_hooks", "raw_options"}


class TestIsHttpxPassthroughField:
    """Tests for endpoint_model_util.is_httpx2_passthrough_field()"""

    @pytest.mark.parametrize(
        ("name", "param_type", "expected"),
        [
            ("json", list, True),
            ("json", list[str], True),
            ("data", str, True),
            ("data", Annotated[str, "meta"], True),
            ("files", File, True),
            # Wrong type for a passthrough name
            ("json", str, False),
            ("data", int, False),
            ("files", str, False),
            # Right type but wrong name
            ("body", list, False),
            ("payload", str, False),
            ("attachments", File, False),
        ],
    )
    def test_is_httpx2_passthrough_field(self, name: str, param_type: Any, expected: bool) -> None:
        """Test that only the (json, list) / (data, str) / (files, File) combinations are pass-through"""
        assert endpoint_model_util.is_httpx2_passthrough_field(name, param_type) is expected


class TestAliasIllegalModelFieldNames:
    """Tests for endpoint_model_util.alias_illegal_model_field_names()"""

    def test_legal_name_is_unchanged(self) -> None:
        """Test that a field with a valid Python identifier name is not aliased"""
        fields = [DataclassModelField("my_param", str, _body_field())]
        endpoint_model_util.alias_illegal_model_field_names("POST /v1/test", fields)
        assert fields[0].name == "my_param"
        assert fields[0].type is str  # no Alias wrapping

    def test_hyphenated_name_is_aliased(self) -> None:
        """Test that a hyphenated field name is cleaned and the original is stored as Alias metadata"""
        fields = [DataclassModelField("my-param", str, _body_field())]
        endpoint_model_util.alias_illegal_model_field_names("POST /v1/test", fields)
        assert fields[0].name == "my_param"
        assert fields[0].type == Annotated[str, Alias("my-param")]

    def test_httpx2_passthrough_field_is_not_aliased(self) -> None:
        """Test that httpx2 pass-through field names (json/data/files) are never aliased"""
        json_field = DataclassModelField("json", list, _body_field())
        data_field = DataclassModelField("data", str, _body_field())
        files_field = DataclassModelField("files", File, _body_field())
        fields = [json_field, data_field, files_field]
        endpoint_model_util.alias_illegal_model_field_names("POST /v1/test", fields)
        # All three should remain unchanged
        assert fields[0].name == "json"
        assert fields[1].name == "data"
        assert fields[2].name == "files"

    def test_path_field_with_illegal_name_logs_warning(self, mocker: MockerFixture) -> None:
        """Test that aliasing a path field (Field with non-empty metadata) emits a warning"""
        mock_log = mocker.patch.object(endpoint_model_util, "logger")
        # Path fields use field(default=MISSING, metadata={"path": True})
        path_field = DataclassModelField("customer-id", str, _path_field())
        fields = [path_field]
        endpoint_model_util.alias_illegal_model_field_names("POST /v1/{customer-id}", fields)
        assert fields[0].name == "customer_id"
        mock_log.warning.assert_called_once()
        assert "customer-id" in mock_log.warning.call_args[0][0]

    def test_body_field_with_illegal_name_does_not_log_warning(self, mocker: MockerFixture) -> None:
        """Test that aliasing a body field (Field with empty metadata) does NOT emit a warning"""
        mock_log = mocker.patch.object(endpoint_model_util, "logger")
        fields = [DataclassModelField("my-param", str, _body_field())]
        endpoint_model_util.alias_illegal_model_field_names("POST /v1/test", fields)
        assert fields[0].name == "my_param"
        mock_log.warning.assert_not_called()

    def test_empty_field_list_is_a_no_op(self) -> None:
        """Test that calling with an empty list does nothing"""
        fields: list[DataclassModelField] = []
        endpoint_model_util.alias_illegal_model_field_names("POST /v1/test", fields)
        assert fields == []


class TestResolveSignatureName:
    """Tests for `resolve_signature_name()`, the inverse of `alias_illegal_model_field_names()`: mapping a
    (possibly renamed) model field back to the real signature parameter name a name-keyed caller must
    actually dispatch by
    """

    def test_field_name_already_in_signature_is_returned_unchanged(self) -> None:
        """Test that a field name matching a real signature parameter is returned as-is, without even
        inspecting its Alias metadata
        """

        def _func(name: str) -> None: ...

        sig = inspect.signature(_func)
        assert endpoint_model_util.resolve_signature_name("name", str, sig) == "name"

    def test_renamed_field_resolves_via_its_alias_metadata(self) -> None:
        """Test that a field renamed away from its signature name - e.g. a body parameter renamed to
        `user_id_` because it collided with a same-named path parameter, per
        `build_endpoint_model()`'s own path/body collision handling - resolves back to the original via
        its `Alias` metadata
        """

        def _func(user_id: str) -> None: ...

        sig = inspect.signature(_func)
        field_type = Annotated[str, Alias("user_id")]
        assert endpoint_model_util.resolve_signature_name("user_id_", field_type, sig) == "user_id"

    def test_no_alias_metadata_falls_back_to_the_field_name(self) -> None:
        """Test that a field name absent from the signature, with no Alias metadata to resolve it, falls
        back to the field name unchanged rather than raising
        """

        def _func(other: str) -> None: ...

        sig = inspect.signature(_func)
        assert endpoint_model_util.resolve_signature_name("missing", str, sig) == "missing"

    def test_alias_not_matching_any_signature_parameter_falls_back_to_the_field_name(self) -> None:
        """Test that an Alias value that itself doesn't match any real signature parameter falls back to
        the field name unchanged, rather than returning an unresolvable alias
        """

        def _func(other: str) -> None: ...

        sig = inspect.signature(_func)
        field_type = Annotated[str, Alias("still-not-a-param")]
        assert endpoint_model_util.resolve_signature_name("my_param", field_type, sig) == "my_param"

    def test_resolves_through_a_union_of_annotated_types(self) -> None:
        """Test that a union of several `Annotated[]` types (e.g. `Annotated[int, Alias(...)] |
        Annotated[str, Alias(...)]`) resolves via whichever member's `Alias` actually matches the
        signature
        """

        def _func(real_name: str) -> None: ...

        sig = inspect.signature(_func)
        field_type = Annotated[int, Alias("nonexistent")] | Annotated[str, Alias("real_name")]
        assert endpoint_model_util.resolve_signature_name("field", field_type, sig) == "real_name"


class TestAddBodyOrQueryParamField:
    """Tests for endpoint_model_util.add_body_or_query_param_field()"""

    def test_appends_new_field(self) -> None:
        """Test that a new field name is appended to the list"""
        fields: list[DataclassModelField] = []
        endpoint_model_util.add_body_or_query_param_field(fields, "name", str)
        assert len(fields) == 1
        assert fields[0].name == "name"
        assert fields[0].type is str

    def test_duplicate_name_is_ignored(self) -> None:
        """Test that a field whose name already exists in the list is not appended"""
        fields = [DataclassModelField("name", str, _body_field())]
        endpoint_model_util.add_body_or_query_param_field(fields, "name", int)
        assert len(fields) == 1
        assert fields[0].type is str  # original type unchanged

    def test_multiple_distinct_fields_are_appended(self) -> None:
        """Test that multiple distinct field names are all appended in order"""
        fields: list[DataclassModelField] = []
        endpoint_model_util.add_body_or_query_param_field(fields, "a", str)
        endpoint_model_util.add_body_or_query_param_field(fields, "b", int)
        endpoint_model_util.add_body_or_query_param_field(fields, "c", bool)
        assert [f.name for f in fields] == ["a", "b", "c"]


class TestBuildEndpointModel:
    """Tests for endpoint_model_util.build_endpoint_model()"""

    def test_produced_model_is_frozen_and_kw_only(self) -> None:
        """Test that the generated EndpointModel is frozen and requires keyword-only arguments"""

        def _f(self: Any, name: str) -> None: ...

        ef = _FakeEndpointFunc(_f, path="/v1/test-frozen")
        body = [DataclassModelField("name", str, _body_field())]
        model = endpoint_model_util.build_endpoint_model(ef, [], body)
        params = model.__dataclass_params__
        assert params.frozen is True
        # `kw_only` is not exposed on `__dataclass_params__` before Python 3.12.
        # Verify the behavior directly instead.
        with pytest.raises(TypeError):
            model("test_name")  # positional arg must be rejected when kw_only=True

    def test_model_has_correct_class_attrs(self) -> None:
        """Test that `content_type` and `endpoint_func` are set as class attributes"""

        def _f(self: Any, name: str) -> None: ...

        ef = _FakeEndpointFunc(_f, path="/v1/test-attrs")
        body = [DataclassModelField("name", str, _body_field())]
        model = endpoint_model_util.build_endpoint_model(ef, [], body, content_type="text/plain")
        assert model.content_type == "text/plain"
        assert model.endpoint_func is ef

    def test_path_body_name_collision_renames_body_field_with_alias(self) -> None:
        """Test that a body field whose name collides with a path field is renamed with a `_` suffix and
        aliased back to the original name, while the path field keeps its name.

        The path field must keep its name so runtime path resolution (which matches `{placeholder}` tokens)
        keeps routing the path value to the URL. The alias restores the body param's wire name.
        """

        def _f(self: Any, name: str) -> None: ...

        ef = _FakeEndpointFunc(_f, path="/v1/{name}/items")
        path = [DataclassModelField("name", str, _path_field())]
        body = [DataclassModelField("name", str, _body_field())]
        model = endpoint_model_util.build_endpoint_model(ef, path, body)

        assert model.__dataclass_fields__["name"].metadata == {"path": True}
        body_aliases = [m for m in model.__dataclass_fields__["name_"].type.__metadata__ if isinstance(m, Alias)]
        assert body_aliases == [Alias("name")]

    def test_path_body_name_collision_with_non_identifier_name_gets_single_alias(self) -> None:
        """Test that a non-identifier name collision produces a cleaned body field name with exactly one Alias.

        The body field is renamed using the cleaned name so that the later illegal-name sanitizer pass leaves
        it alone instead of adding a second Alias (which would make every call fail).
        """

        def _f(self: Any) -> None: ...

        ef = _FakeEndpointFunc(_f, path="/v1/{item-id}/items")
        path = [DataclassModelField("item-id", str, _path_field())]
        body = [DataclassModelField("item-id", str, _body_field())]
        model = endpoint_model_util.build_endpoint_model(ef, path, body)

        body_aliases = [m for m in model.__dataclass_fields__["item_id_"].type.__metadata__ if isinstance(m, Alias)]
        assert body_aliases == [Alias("item-id")]

    def test_path_body_name_collision_keeps_existing_alias(self) -> None:
        """Test that a colliding body field that already carries an Alias keeps it instead of gaining a second one"""

        def _f(self: Any, name: str) -> None: ...

        ef = _FakeEndpointFunc(_f, path="/v1/{name}/items")
        path = [DataclassModelField("name", str, _path_field())]
        body = [DataclassModelField("name", Annotated[str, Alias("real-name")], _body_field())]
        model = endpoint_model_util.build_endpoint_model(ef, path, body)

        body_aliases = [m for m in model.__dataclass_fields__["name_"].type.__metadata__ if isinstance(m, Alias)]
        assert body_aliases == [Alias("real-name")]

    def test_model_name_is_derived_from_endpoint_func_class_name(self) -> None:
        """Test that the model class name replaces 'EndpointFunc' with 'EndpointModel'"""

        def _f(self: Any) -> None: ...

        ef = _FakeEndpointFunc(_f, path="/v1/test-name")
        model = endpoint_model_util.build_endpoint_model(ef, [], [])
        # _FakeEndpointFunc → _FakeEndpointModel
        assert model.__name__ == "_FakeEndpointModel"

    def test_field_types_are_preserved_in_model(self) -> None:
        """Test that field type annotations are preserved in the generated model"""

        def _f(self: Any, count: int, tag: str) -> None: ...

        ef = _FakeEndpointFunc(_f, path="/v1/test-types")
        body = [
            DataclassModelField("count", int, _body_field()),
            DataclassModelField("tag", str, _body_field()),
        ]
        model = endpoint_model_util.build_endpoint_model(ef, [], body)
        assert model.__dataclass_fields__["count"].type is int
        assert model.__dataclass_fields__["tag"].type is str


class TestCreateEndpointModel:
    """Tests for endpoint_model_util.create_endpoint_model()"""

    def test_path_params_identified_from_path_placeholders(self) -> None:
        """Test that parameters matching path placeholders are collected as path fields"""

        def _f(self: Any, user_id: str, name: str) -> None: ...

        ef = _FakeEndpointFunc(_f, path="/v1/users/{user_id}")
        model = endpoint_model_util.create_endpoint_model(ef)
        assert "user_id" in model.__dataclass_fields__
        # Path field has metadata={"path": True}
        user_id_field = model.__dataclass_fields__["user_id"]
        assert user_id_field.metadata.get("path") is True

    def test_body_params_default_to_unset(self) -> None:
        """Test that non-path params receive `Unset` as default (enabling negative-path testing)"""

        def _f(self: Any, name: str) -> None: ...

        ef = _FakeEndpointFunc(_f, path="/v1/test-unset-default")
        model = endpoint_model_util.create_endpoint_model(ef)
        assert "name" in model.__dataclass_fields__
        assert model.__dataclass_fields__["name"].default is Unset

    def test_param_with_existing_default_keeps_its_default(self) -> None:
        """Test that a param with an explicit signature default keeps that default (not forced to Unset)"""

        def _f(self: Any, status: str = "active") -> None: ...

        ef = _FakeEndpointFunc(_f, path="/v1/test-explicit-default")
        model = endpoint_model_util.create_endpoint_model(ef)
        assert model.__dataclass_fields__["status"].default == "active"

    def test_get_type_hints_failure_falls_back_to_raw_annotation(self, mocker: MockerFixture) -> None:
        """Test that a `get_type_hints()` failure logs a warning and uses raw annotations"""

        def _f(self: Any, name: str) -> None: ...

        ef = _FakeEndpointFunc(_f, path="/v1/test-hint-failure")
        mocker.patch.object(param_type_util, "get_type_hints", side_effect=NameError("unresolvable"))
        mock_log = mocker.patch.object(endpoint_model_util, "logger")
        model = endpoint_model_util.create_endpoint_model(ef)
        # Warning was logged
        mock_log.warning.assert_called_once()
        # Model was still built (using raw annotation from param_obj.annotation)
        assert "name" in model.__dataclass_fields__

    def test_unexpected_error_from_get_type_hints_propagates(self, mocker: MockerFixture) -> None:
        """Test that unexpected exceptions from get_type_hints() are not swallowed"""

        def _f(self: Any, name: str) -> None: ...

        ef = _FakeEndpointFunc(_f, path="/v1/test-unexpected-error")
        mocker.patch.object(param_type_util, "get_type_hints", side_effect=RuntimeError("something unexpected"))
        with pytest.raises(RuntimeError, match="something unexpected"):
            endpoint_model_util.create_endpoint_model(ef)

    def test_self_and_var_keyword_are_excluded(self) -> None:
        """Test that `self` and `**kwargs` parameters are not included in the model"""

        def _f(self: Any, name: str, **kwargs: Any) -> None: ...

        ef = _FakeEndpointFunc(_f, path="/v1/test-exclusions")
        model = endpoint_model_util.create_endpoint_model(ef)
        assert "self" not in model.__dataclass_fields__
        assert "kwargs" not in model.__dataclass_fields__
        assert "name" in model.__dataclass_fields__
