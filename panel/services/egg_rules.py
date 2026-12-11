"""
Validate egg-variable values against the Laravel validation rule strings the
eggs ecosystem ships (e.g. ``required|string|max:20``, ``required|regex:/^.+$/``).

Supports the subset of rules that actually occurs in egg definitions; unknown
rules are ignored (matching the panel's permissive handling of community eggs)
so an exotic rule never bricks a server update.
"""

import re

from rest_framework import serializers

TRUTHY = {"1", "0", "true", "false", "on", "off", "yes", "no"}


def validate_value(value, rules: str | None, *, field: str = "value"):
    """Raise serializers.ValidationError({field: msg}) if ``value`` violates
    ``rules``. Returns the value (as a string) on success."""
    rule_list = [rule for rule in (rules or "").split("|") if rule]
    names = [rule.split(":", 1)[0] for rule in rule_list]

    text = "" if value is None else str(value)

    if not text:
        if "required" in names:
            raise _error(field, "This variable is required.")
        return text  # nullable / not required: empty is fine

    for rule in rule_list:
        name, _, argument = rule.partition(":")
        if name in ("required", "nullable", "sometimes", "string", "present"):
            continue
        elif name in ("numeric", "integer", "int"):
            pattern = r"^-?\d+$" if name != "numeric" else r"^-?\d+(\.\d+)?$"
            if not re.match(pattern, text):
                raise _error(field, "This variable must be a number.")
        elif name in ("boolean", "bool"):
            if text.lower() not in TRUTHY:
                raise _error(field, "This variable must be a boolean value.")
        elif name == "max":
            if _numeric_or_length(text) > float(argument):
                raise _error(field, f"This variable may not be greater than {argument}.")
        elif name == "min":
            if _numeric_or_length(text) < float(argument):
                raise _error(field, f"This variable must be at least {argument}.")
        elif name in ("between", "digits_between"):
            low, high = argument.split(",")
            measure = len(text) if name == "digits_between" else _numeric_or_length(text)
            if not float(low) <= measure <= float(high):
                raise _error(field, f"This variable must be between {low} and {high}.")
        elif name == "in":
            if text not in argument.split(","):
                raise _error(field, f"This variable must be one of: {argument}.")
        elif name == "regex":
            pattern = argument
            if pattern.startswith("/"):
                pattern = pattern[1 : pattern.rfind("/")]
            if not re.search(pattern, text):
                raise _error(field, "This variable does not match the required format.")
        elif name == "url":
            if not re.match(r"^https?://", text):
                raise _error(field, "This variable must be a valid URL.")
        elif name == "alpha_num":
            if not text.isalnum():
                raise _error(field, "This variable may only contain letters and numbers.")
        elif name == "alpha_dash":
            if not re.match(r"^[\w-]+$", text):
                raise _error(field, "This variable may only contain letters, numbers, dashes and underscores.")
        # Unknown rules are ignored on purpose.

    return text


def _numeric_or_length(text: str) -> float:
    """Laravel's max/min measure numbers numerically, strings by length."""
    try:
        return float(text)
    except ValueError:
        return float(len(text))


def _error(field: str, message: str):
    return serializers.ValidationError({field: message})
