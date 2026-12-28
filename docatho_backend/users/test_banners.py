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


def _local_storage(settings, tmp_path):
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    }
    settings.MEDIA_ROOT = tmp_path


def test_admin_manages_banners_from_the_dashboard(auth_client, settings, tmp_path):
    from docatho_backend.testing.factories import AdminUserFactory
    from docatho_backend.testing.factories import UserFactory

    _local_storage(settings, tmp_path)
    admin = auth_client(AdminUserFactory())
    png = SimpleUploadedFile("promo.png", b"\x89PNG", content_type="image/png")
    url = admin.post("/api/uploads/", {"file": png}, format="multipart").json()["url"]

    created = admin.post(
        "/api/admin/banners/",
        {"image_url": url, "title": "Flu shots", "link": "/tests", "order": 1},
        format="json",
    )
    assert created.status_code == 201, created.data
    banner_id = created.data["id"]

    home = auth_client(UserFactory()).get("/api/dashboard/").json()
    assert [b["link"] for b in home["banners"]] == ["/tests"]

    # Hiding it pulls it from the app without deleting it.
    assert admin.patch(f"/api/admin/banners/{banner_id}/", {"is_active": False}, format="json").status_code == 200
    assert auth_client(UserFactory()).get("/api/dashboard/").json()["banners"] == []

    # Only files our upload endpoint stored, and only screens the app has.
    assert admin.post("/api/admin/banners/", {"image_url": "https://evil.example/x.png"}, format="json").status_code == 400
    assert admin.post("/api/admin/banners/", {"image_url": url, "link": "/admin"}, format="json").status_code == 400

    assert admin.delete(f"/api/admin/banners/{banner_id}/").status_code == 204


def test_banner_admin_api_is_staff_only(auth_client):
    from docatho_backend.testing.factories import UserFactory

    assert auth_client(UserFactory()).get("/api/admin/banners/").status_code == 403
