"""Known values remain typed when nested beside opaque Trino/connector types."""

from typing import Any

import pytest

from just_another_mcp_trino.values import result_converter

PRECISE_TIMESTAMP = "2024-01-02 03:04:05.123456789012"
EXPECTED_TIMESTAMP = "2024-01-02T03:04:05.123456789012"


@pytest.mark.parametrize(
    "opaque_type", ["qdigest(double)", "setdigest", "sphericalgeography", "custom_type"]
)
@pytest.mark.parametrize("named", [False, True])
def test_opaque_row_child_does_not_disable_known_siblings(opaque_type: str, named: bool) -> None:
    fields = [opaque_type, "varbinary", "timestamp(12)"]
    if named:
        fields = [
            f"{name} {type_}"
            for name, type_ in zip(("sketch", "payload", "moment"), fields, strict=True)
        ]
    convert = result_converter("row(" + ", ".join(fields) + ")")

    assert convert(["opaque value", "AP8=", PRECISE_TIMESTAMP]) == [
        "opaque value",
        {"base64": "AP8="},
        EXPECTED_TIMESTAMP,
    ]


def test_opaque_child_under_array_map_and_quoted_row_fields() -> None:
    convert = result_converter(
        "array(map(integer, row(\"sketch, ()\" custom_type(10, 'x,y'), "
        '"a""b" varbinary, "moment" timestamp(12))))'
    )

    assert convert([{"7": ["opaque value", "AP8=", PRECISE_TIMESTAMP]}, None]) == [
        {"entries": [[7, ["opaque value", {"base64": "AP8="}, EXPECTED_TIMESTAMP]]]},
        None,
    ]


def test_opaque_map_value_does_not_disable_binary_key_conversion() -> None:
    assert result_converter("map(varbinary, array(custom_type))")({"AP8=": ["opaque"]}) == {
        "entries": [[{"base64": "AP8="}, ["opaque"]]],
    }


@pytest.mark.parametrize("type_name", ["custom_type", "qdigest(double)", "malformed("])
def test_opaque_or_unparseable_leaf_keeps_raw_json(type_name: str) -> None:
    value = {"opaque": [PRECISE_TIMESTAMP, "AP8=", None]}
    assert result_converter(type_name)(value) == value


def test_boolean_map_keys_remain_boolean() -> None:
    assert result_converter("map(boolean, varchar)")({"true": "yes", "false": "no"}) == {
        "entries": [[True, "yes"], [False, "no"]],
    }


@pytest.mark.parametrize("key", ["invalid", "1", "", 1])
def test_invalid_boolean_map_key_is_rejected(key: Any) -> None:
    with pytest.raises(ValueError, match="Invalid Trino boolean map key"):
        result_converter("map(boolean, varchar)")({key: "value"})
