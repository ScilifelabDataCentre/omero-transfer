"""The SciLifeLab OMERO assets ship with the app and are served as static files."""

from pathlib import Path

import pytest
from django.contrib.staticfiles import finders


@pytest.mark.parametrize(
    "name",
    [
        "jobs/app.css",
        "jobs/img/scilifelab_omero_logo.svg",
        "jobs/img/favicon-16x16.png",
        "jobs/img/favicon-32x32.png",
        "jobs/fonts/roboto-latin-wght-normal.woff2",
        # The SIL Open Font License has to travel with the font.
        "jobs/fonts/LICENSE.txt",
    ],
)
def test_asset_is_found(name):
    assert finders.find(name)


def test_css_uses_the_brand_palette_and_font():
    css = Path(finders.find("jobs/app.css")).read_text()

    # Same values as omero-landing-page's hugo/assets/css/styles.css.
    assert "--scilife-teal: #045c64;" in css
    assert "--scilife-lime: #a7c947;" in css
    assert "--scilife-grape: #491f53;" in css
    assert 'url("fonts/roboto-latin-wght-normal.woff2")' in css


def test_font_license_is_the_open_font_license():
    text = Path(finders.find("jobs/fonts/LICENSE.txt")).read_text()

    assert "SIL Open Font License" in text
