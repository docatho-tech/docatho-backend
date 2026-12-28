"""Admin API for the patient app's home-carousel banners.

The dashboard uploads the picture through ``/api/uploads/`` first and sends
back the URL it got; this module turns that URL into the storage name the
``ImageField`` holds. Only names the upload endpoint itself mints are
accepted, so an admin cannot point a banner at an arbitrary file or host.
"""

import re
from urllib.parse import urlparse

from django.core.files.storage import default_storage
from rest_framework import serializers
from rest_framework import viewsets

from docatho_backend.masters.permissions import IsAdmin
from docatho_backend.orders.paginators import GenericPaginationClass
from docatho_backend.users.models import Banner

# Screens the app's BannerSlider can `router.push` to. Anything else would be a
# dead tap on the patient's home screen, so the API refuses it.
BANNER_LINKS = ("", "/doctors", "/tests", "/medicines", "/diagnostics")

_UPLOAD_NAME = re.compile(r"(uploads/[0-9a-f]{32}\.(?:jpe?g|png|webp|gif))$")


class AdminBannerSerializer(serializers.ModelSerializer):
    image = serializers.SerializerMethodField()
    image_url = serializers.CharField(write_only=True, required=False)
    link = serializers.ChoiceField(choices=BANNER_LINKS, required=False, allow_blank=True)

    class Meta:
        model = Banner
        fields = ("id", "image", "image_url", "title", "link", "order", "is_active", "updated_at")
        read_only_fields = ("id", "image", "updated_at")

    def get_image(self, obj):
        if not obj.image:
            return ""
        request = self.context.get("request")
        url = obj.image.url
        return request.build_absolute_uri(url) if request else url

    def validate_image_url(self, value):
        match = _UPLOAD_NAME.search(urlparse(value).path)
        if not match or not default_storage.exists(match.group(1)):
            raise serializers.ValidationError(
                "Upload the image again — that file isn't one this server stored.",
            )
        return match.group(1)

    def validate(self, attrs):
        if self.instance is None and not attrs.get("image_url"):
            raise serializers.ValidationError({"image_url": "A banner needs an image."})
        return attrs

    def _apply_image(self, validated_data):
        name = validated_data.pop("image_url", None)
        if name:
            validated_data["image"] = name
        return validated_data

    def create(self, validated_data):
        return super().create(self._apply_image(validated_data))

    def update(self, instance, validated_data):
        return super().update(instance, self._apply_image(validated_data))


class AdminBannerViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAdmin]
    serializer_class = AdminBannerSerializer
    pagination_class = GenericPaginationClass
    queryset = Banner.objects.all()
    filterset_fields = ["is_active"]
    ordering_fields = ["order", "updated_at"]
    ordering = ["order", "id"]
