import pytest
from django.contrib.auth import get_user_model

LOCKED = "Too many failed logins. Try again in 15 minutes."


@pytest.fixture
def sylvia(db):
    return get_user_model().objects.create_user("sylvia", password="right-pw")


def login(client, password, username="sylvia"):
    return client.post("/accounts/login/", {"username": username, "password": password})


def test_five_wrong_passwords_lock_the_account(client, sylvia):
    for _ in range(5):
        assert LOCKED not in login(client, "wrong").content.decode()

    response = login(client, "right-pw")

    assert response.status_code == 200
    assert LOCKED in response.content.decode()
    assert "_auth_user_id" not in client.session


def test_the_lock_ignores_the_username_case(client, sylvia):
    for _ in range(5):
        login(client, "wrong", username="Sylvia")

    assert LOCKED in login(client, "right-pw").content.decode()


def test_a_good_login_resets_the_count(client, sylvia):
    for _ in range(4):
        login(client, "wrong")
    assert login(client, "right-pw").status_code == 302
    client.logout()

    for _ in range(4):
        login(client, "wrong")

    assert login(client, "right-pw").status_code == 302


def test_other_users_are_not_locked(client, sylvia):
    get_user_model().objects.create_user("bob", password="bob-pw")
    for _ in range(5):
        login(client, "wrong")

    assert login(client, "bob-pw", username="bob").status_code == 302
