"""The home carousel reads admin-managed banners, not hardcoded URLs."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from docatho_backend.users.models import Banner

pytestmark = pytest.mark.django_db


def test_dashboard_lists_only_active_banners_in_order(client, settings, tmp_path):
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    }
    settings.MEDIA_ROOT = tmp_path
    img = lambda n: SimpleUploadedFile(n, b"x", content_type="image/png")  # noqa: E731
    Banner.objects.create(image=img("b.png"), link="/tests", order=2)
    Banner.objects.create(image=img("a.png"), link="/doctors", order=1)
    Banner.objects.create(image=img("off.png"), is_active=False)

    data = client.get("/api/dashboard/").json()

    assert [b["link"] for b in data["banners"]] == ["/doctors", "/tests"]
    assert data["marketing_urls"] == [b["image"] for b in data["banners"]]
