"""The Laravel egg-variable rule validator."""

import pytest
from rest_framework.serializers import ValidationError

from panel.services.egg_rules import validate_value


def ok(value, rules):
    return validate_value(value, rules)


def bad(value, rules):
    with pytest.raises(ValidationError):
        validate_value(value, rules)


def test_required():
    bad("", "required|string")
    bad(None, "required|string")
    ok("x", "required|string")


def test_nullable_allows_empty():
    assert ok("", "nullable|string|max:20") == ""
    assert ok(None, "nullable|numeric") == ""


def test_numeric_and_integer():
    ok("42", "required|numeric")
    ok("4.5", "required|numeric")
    bad("4.5", "required|integer")
    bad("abc", "required|numeric")


def test_boolean():
    ok("true", "required|boolean")
    ok("0", "required|boolean")
    bad("maybe", "required|boolean")


def test_max_is_numeric_for_numbers_and_length_for_strings():
    ok("512", "required|numeric|max:1024")
    bad("2048", "required|numeric|max:1024")
    ok("short", "required|string|max:20")
    bad("x" * 21, "required|string|max:20")


def test_between():
    ok("5", "required|numeric|between:1,10")
    bad("50", "required|numeric|between:1,10")


def test_in():
    ok("paper", "required|string|in:paper,spigot,vanilla")
    bad("forge", "required|string|in:paper,spigot,vanilla")


def test_regex():
    ok("server.jar", r"required|regex:/^([\w\d._-]+)(\.jar)$/")
    bad("server.zip", r"required|regex:/^([\w\d._-]+)(\.jar)$/")


def test_unknown_rules_ignored():
    ok("anything", "required|some_exotic_rule:42")
