import pytest

from apps.core.phone import normalize_phone


@pytest.mark.parametrize("typed", ["+23276123456", "076123456", "76123456", "+232 76 123 456", "0023276123456", "(076) 123-456"])
def test_sierra_leone_numbers_become_one_international_form(typed):
    assert normalize_phone(typed) == "+23276123456"


def test_other_countries_are_kept_and_nonsense_is_refused():
    assert normalize_phone("+44 7700 900123") == "+447700900123" and normalize_phone("") == ""
    for bad in ["abc", "+232 761", "123", "+0123456789", "+23276123456789"]:
        with pytest.raises(ValueError):
            normalize_phone(bad)


def test_a_profile_stores_the_international_form(world):
    from .conftest import client_for

    c = client_for(world["admin_a"], "alpha")
    r = c.patch("/api/v1/auth/profile/", {"phone": "076 123 456"}, format="json")
    assert r.status_code == 200, r.content
    world["admin_a"].refresh_from_db()
    assert world["admin_a"].phone == "+23276123456"
    assert c.patch("/api/v1/auth/profile/", {"phone": "12"}, format="json").status_code == 400
