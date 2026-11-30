from omero_transfer.secrets import mask, user_label


def test_session_token_is_never_shown():
    assert user_label("3f2b9c1e-8a4d-4e6f-9b2a-1c3d5e7f9a0b") == "(session token)"


def test_ordinary_username_is_shown():
    assert user_label("alice") == "alice"


def test_mask_hides_given_secrets_and_session_tokens():
    out = mask(
        "login -w hunter2 ok; Using session 0f8fad5b-d9cb-469f-a165-70867728950e",
        ["hunter2"],
    )
    assert out == "login -w *** ok; Using session (session token)"


def test_mask_ignores_empty_secret():
    assert mask("abc", [""]) == "abc"


def test_mask_leaves_ordinary_text():
    assert mask("Dataset:12 packed into /archives/job-3/archive.zip") == (
        "Dataset:12 packed into /archives/job-3/archive.zip"
    )
