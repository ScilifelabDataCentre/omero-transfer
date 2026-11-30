"""OmeroCli against a real OMERO 5.6.16, to prove the ported error handling."""

import pytest

from omero_transfer.errors import CredentialsRefused, LoginFailed

from .conftest import HOST

pytestmark = pytest.mark.integration


def test_member_logs_in_and_lands_in_the_requested_group(cli, omero_users):
    cli.login(HOST, "dst-lab", "alice", omero_users["alice"])

    assert cli.run("sessions", "group").stdout.strip().startswith("ExperimenterGroup:")


def test_wrong_password_is_refused_credentials(cli, omero_users):
    with pytest.raises(CredentialsRefused):
        cli.login(HOST, "dst-lab", "alice", "wrong-password")


def test_unknown_user_is_refused_credentials(cli, omero_users):
    with pytest.raises(CredentialsRefused):
        cli.login(HOST, "dst-lab", "nobody", "whatever")


def test_non_member_fails_at_login(cli, omero_users):
    # With -g, OMERO rejects the login itself, as it does for the scripts.
    with pytest.raises(LoginFailed):
        cli.login(HOST, "dst-lab", "bob", omero_users["bob"])


def test_missing_group_fails_at_login(cli, omero_users):
    with pytest.raises(LoginFailed):
        cli.login(HOST, "no-such-group", "alice", omero_users["alice"])


def test_unreachable_server_is_not_a_credential_failure(cli, omero_users):
    with pytest.raises(LoginFailed) as excinfo:
        cli.login("localhost:4999", "dst-lab", "alice", omero_users["alice"])

    assert not isinstance(excinfo.value, CredentialsRefused)


def test_is_alive_false_after_logout(cli, omero_users):
    cli.login(HOST, "src-lab", "alice", omero_users["alice"])
    assert cli.is_alive() is True

    cli.logout()

    assert cli.is_alive() is False
