from omero_transfer.secrets import user_label


def test_session_token_is_never_shown():
    assert user_label("3f2b9c1e-8a4d-4e6f-9b2a-1c3d5e7f9a0b") == "(session token)"


def test_ordinary_username_is_shown():
    assert user_label("alice") == "alice"
