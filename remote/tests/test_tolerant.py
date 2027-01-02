"""Reading values whose shape nobody promises: odd input is "no answer", never an error."""

import pytest

from strawberry_remote.common.jsontree import (
    all_values,
    first_value,
    table_or_empty,
    walk_items,
)
from strawberry_remote.common.tolerant import (
    count_or_none,
    dict_or_none,
    list_or_none,
    nonblank_text_or_none,
    number_or_none,
    snowflake_as_int,
    text_or_none,
    whole_number_or_none,
)


@pytest.mark.parametrize(
    ("value", "text", "nonblank"),
    [
        ("hello", "hello", "hello"),
        (" padded ", " padded ", " padded "),
        ("", None, None),
        ("   ", "   ", None),
        (None, None, None),
        (5, None, None),
        (b"bytes", None, None),
        (["x"], None, None),
    ],
)
def test_text_is_a_string_with_something_in_it(value, text, nonblank):
    assert text_or_none(value) == text
    assert nonblank_text_or_none(value) == nonblank


@pytest.mark.parametrize(
    ("value", "count"),
    [(0, 0), (7, 7), (-1, None), (True, None), (1.0, None), ("3", None), (None, None)],
)
def test_a_count_is_a_whole_number_that_is_not_negative(value, count):
    assert count_or_none(value) == count


@pytest.mark.parametrize(
    ("value", "number"),
    [(3, 3), (2.5, 2.5), (0, 0), ("3", None), (None, None), ([1], None)],
)
def test_a_number_is_an_integer_or_a_float(value, number):
    assert number_or_none(value) == number


@pytest.mark.parametrize(
    ("value", "whole"),
    [
        (14399, 14399),
        ("14399", 14399),
        ("12a", None),
        ("", None),
        (1.5, None),
        (None, None),
        ("-3", None),
    ],
)
def test_a_whole_number_may_come_as_digits(value, whole):
    assert whole_number_or_none(value) == whole


def test_a_list_or_an_object_is_itself_and_anything_else_is_nothing():
    assert list_or_none([1]) == [1] and list_or_none({"a": 1}) is None
    assert dict_or_none({"a": 1}) == {"a": 1} and dict_or_none([1]) is None
    assert list_or_none("x") is None and dict_or_none(None) is None


@pytest.mark.parametrize(
    ("value", "number"),
    [
        ("80351110224678912", 80351110224678912),
        (80351110224678912, 80351110224678912),
        ("abc", 0),
        (None, 0),
        ("", 0),
        ("1.5", 0),
    ],
)
def test_a_snowflake_is_a_number_and_anything_else_sorts_first(value, number):
    assert snowflake_as_int(value) == number


TREE = {
    "a": {"id": 1, "items": [{"id": 2}, {"deep": [{"id": 3}]}]},
    "id": 0,
    "flag": True,
}


def test_walking_finds_every_key_at_every_depth_in_order():
    assert [k for k, _ in walk_items(TREE)] == [
        "a",
        "id",
        "items",
        "id",
        "deep",
        "id",
        "id",
        "flag",
    ]


def test_the_first_value_is_the_outermost_earliest_and_none_when_absent():
    assert first_value(TREE, "id") == 1
    assert first_value(TREE, "flag") is True
    assert first_value(TREE, "missing") is None
    assert first_value(None, "id") is None and first_value("text", "id") is None


def test_every_value_under_a_key_is_found_in_walk_order():
    assert all_values(TREE, "id") == [1, 2, 3, 0]
    assert all_values([TREE, {"id": 9}], "id") == [1, 2, 3, 0, 9]
    assert all_values(TREE, "missing") == []


def test_a_table_is_an_object_or_an_empty_one():
    assert table_or_empty({"a": 1}) == {"a": 1}
    for odd in (None, [1], "x", 3):
        assert table_or_empty(odd) == {}
