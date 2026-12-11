"""Phone numbers are stored in international E.164 form (``+23276123456``) whatever the person typed.

Sierra Leone (+232) is assumed when no country code is given: ``076 123 456``, ``76123456`` and ``+232 76 123 456`` all become ``+23276123456``.
The country picker on the website always sends a full international number, so numbers of other countries are kept as they are.
"""
import re

from rest_framework import serializers

DEFAULT_CC = "232"
E164 = re.compile(r"^\+[1-9]\d{7,14}$")


def normalize_phone(value, default_cc=DEFAULT_CC):
    """Returns the E.164 number, or raises ValueError. Blank stays blank."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    plus = raw.startswith("+")
    digits = re.sub(r"\D", "", raw)
    if not plus:
        if digits.startswith("00"):
            digits, plus = digits[2:], True
        elif digits.startswith("0"):
            digits = default_cc + digits[1:]
        elif len(digits) == 8:  # a local Sierra Leone number typed without the leading zero
            digits = default_cc + digits
    number = "+" + digits
    if not E164.match(number):
        raise ValueError("Enter a valid phone number.")
    if number.startswith("+" + DEFAULT_CC) and len(number) != len(DEFAULT_CC) + 9:
        raise ValueError("A Sierra Leone number has 8 digits after +232.")
    return number


class PhoneField(serializers.CharField):
    """Accepts any common way of typing a number and hands the rest of the code the E.164 form."""

    default_error_messages = {"invalid": "Enter a valid phone number."}

    def __init__(self, **kwargs):
        kwargs.setdefault("max_length", 30)
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        try:
            return normalize_phone(value)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc)) from exc
