import string

import pytest

from app.codes import generate_code, is_valid_code


def test_generated_code_length_and_charset():
    code = generate_code()
    assert len(code) == 6
    assert all(c in string.ascii_letters + string.digits for c in code)


def test_generated_code_custom_length():
    assert len(generate_code(10)) == 10


def test_valid_and_invalid_codes():
    assert is_valid_code("my-link_1")
    assert not is_valid_code("ab")          # too short
    assert not is_valid_code("bad code!")   # illegal characters
    assert not is_valid_code("health")      # reserved route name


def test_reserved_and_banned_aliases_are_case_insensitive():
    # Changing letter case must not bypass route or impersonation protection.
    assert not is_valid_code("Health")
    assert not is_valid_code("ADMIN")
    assert not is_valid_code("PayPal")
    assert not is_valid_code("FREE-MONEY")


def test_code_length_bounds():
    assert is_valid_code("a" * 32)          # longest allowed alias
    assert not is_valid_code("a" * 33)      # one character too long
    with pytest.raises(ValueError):
        generate_code(3)                    # generated codes are at least 4
