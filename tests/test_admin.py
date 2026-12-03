from pathlib import Path

from django.test import Client, override_settings

ROOT = Path(__file__).resolve().parent.parent


@override_settings(WHITENOISE_USE_FINDERS=True)
def test_admin_styles_are_served_without_login(db):
    # gunicorn does not serve static files; without them the admin has no
    # styles and its yes/no icons show as broken images.
    response = Client().get("/static/admin/css/base.css")

    assert response.status_code == 200


def test_image_collects_static_files():
    # With DEBUG off, the app serves only what collectstatic put in STATIC_ROOT.
    assert "collectstatic --noinput" in (ROOT / "Dockerfile").read_text()


def test_admin_is_named_after_the_app(admin_client):
    response = admin_client.get("/admin/")

    assert "OMERO transfer admin" in response.content.decode()
