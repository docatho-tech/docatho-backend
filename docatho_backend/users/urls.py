from django.urls import path

from docatho_backend.users.views import RegisterView
from docatho_backend.users.views import SendOTPApiView
from docatho_backend.users.views import VerifyOtpAPIView

from .banners import AdminBannerViewSet
from .places import PlaceAutocompleteView
from .places import PlaceDetailsView
from .views import AdminLoginView
from .views import CreateAddressAPIView
from .views import DashboardView
from .views import ListUsersAPIView
from .views import RegisterView
from .views import UpdateAddressAPIView
from .views import UpdateProfileAPIView
from .views import UserDetailAPIView
from .views import UserProfileView
from .views import user_detail_view
from .views import user_redirect_view
from .views import user_update_view

app_name = "users"
urlpatterns = [
    path("~redirect/", view=user_redirect_view, name="redirect"),
    path("~update/", view=user_update_view, name="update"),
    path("<int:pk>/", view=user_detail_view, name="detail"),
    path("send-otp/", SendOTPApiView.as_view(), name="send-otp"),
    path("verify-otp/", VerifyOtpAPIView.as_view(), name="verify-otp"),
    path("register/", RegisterView.as_view(), name="register"),
    path("update-profile/", UpdateProfileAPIView.as_view(), name="update-profile"),
    path("addresses/", CreateAddressAPIView.as_view(), name="create-address"),
    path("addresses/<int:pk>/", UpdateAddressAPIView.as_view(), name="update-address"),
    path(
        "places/autocomplete/",
        PlaceAutocompleteView.as_view(),
        name="place-autocomplete",
    ),
    path("places/details/", PlaceDetailsView.as_view(), name="place-details"),
    path("admin-login/", AdminLoginView.as_view(), name="admin-login"),
    path("dashboard/", DashboardView.as_view(), name="dashboard"),
    path(
        "admin/banners/",
        AdminBannerViewSet.as_view({"get": "list", "post": "create"}),
        name="admin-banners",
    ),
    path(
        "admin/banners/<int:pk>/",
        AdminBannerViewSet.as_view(
            {"get": "retrieve", "patch": "partial_update", "put": "update", "delete": "destroy"},
        ),
        name="admin-banner-detail",
    ),
    path("profile/", UserProfileView.as_view(), name="profile"),
    path("users/list/", ListUsersAPIView.as_view(), name="list-users"),
    path("<int:pk>/detail/", UserDetailAPIView.as_view(), name="user-detail"),
]
