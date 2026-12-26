from django.db.models import Count
from django.db.models import DecimalField
from django.db.models import Sum
from django.db.models import Value
from django.db.models.functions import Coalesce
from django.http import FileResponse
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import filters
from rest_framework import permissions
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.generics import ListAPIView
from rest_framework.generics import ListCreateAPIView
from rest_framework.generics import RetrieveUpdateDestroyAPIView
from rest_framework.response import Response
from rest_framework.views import APIView

from docatho_backend.healthcare.models import Appointment
from docatho_backend.masters.permissions import IsAdmin
from docatho_backend.masters.permissions import IsProvider
from docatho_backend.orders.analytics import REVENUE_Q
from docatho_backend.orders.models import Order
from docatho_backend.orders.paginators import GenericPaginationClass
from docatho_backend.orders.views import AdminOrderSerializer
from docatho_backend.orders.views import UpdateOrderStatusSerializer
from docatho_backend.orders.views import _notify_status_change
from docatho_backend.providers.earnings import earnings_lines
from docatho_backend.providers.earnings import next_payout
from docatho_backend.providers.earnings import week_total
from docatho_backend.providers.models import OnboardingStatus
from docatho_backend.providers.models import Provider
from docatho_backend.providers.serializers import AdminProviderCreateSerializer
from docatho_backend.providers.serializers import AdminProviderSerializer
from docatho_backend.providers.serializers import ProviderBankSerializer
from docatho_backend.providers.serializers import ProviderSerializer
from docatho_backend.providers.serializers import UserSerializer
from docatho_backend.users.helper import find_user_by_phone
from docatho_backend.users.helper import generate_otp
from docatho_backend.users.models import PhoneOtp

DEC = DecimalField(max_digits=14, decimal_places=2)
ZERO = Value(0, output_field=DEC)

# Status transitions a fulfilling provider is allowed to make (EP-06).
PROVIDER_ALLOWED_STATUSES = {
    Order.Status.APPROVED,
    Order.Status.REJECTED,
    Order.Status.PACKED,
    Order.Status.OUT_FOR_DELIVERY,
    Order.Status.DELIVERED,
}


def _provider_for(user) -> Provider | None:
    return Provider.objects.filter(user=user).first()


class AdminProviderListCreateAPIView(ListCreateAPIView):
    """Admin: list providers (filter by ``provider_type``) and onboard new ones.

    Powers the dashboard's Pharmacies directory and the order
    "assign to pharmacy" picker (call with ``?provider_type=Chemist``).
    """

    permission_classes = [IsAdmin]
    pagination_class = GenericPaginationClass
    # OrderingFilter is a project-wide default backend; naming the list here
    # dropped it, so `?ordering=` was silently ignored on this endpoint.
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ["provider_type", "onboarding_status", "city", "is_online"]
    search_fields = [
        "name",
        "specialty",
        "city",
        "location",
        "poc_name",
        "user__name",
        "user__phone",
    ]
    # Every key here is a sortable header in the dashboard. A `sortKey` the
    # viewset does not list is ignored silently by DRF, so the two lists have
    # to be kept in step.
    ordering_fields = [
        "name",
        "provider_type",
        "city",
        "location",
        "rating_avg",
        "review_count",
        "commission_percent",
        "onboarding_status",
        "invited_at",
        "created_at",
    ]
    queryset = (
        Provider.objects.select_related("user")
        .annotate(complaint_total=Count("complaints"))
        .order_by("-created_at")
    )

    def get_queryset(self):
        """
        `?pipeline=1` narrows to partners that are *not yet live*.

        The onboarding screen needs "anything still being onboarded", which is
        four statuses rather than one, and a filterset field can only match a
        single value. Filtering it in the client instead was worse: the header
        count came from the API and the rows came from the filter, so a page
        of six approved doctors rendered as "Doctors 6" above an empty table.
        """
        queryset = super().get_queryset()
        if self.request.query_params.get("pipeline") in ("1", "true", "True"):
            return queryset.exclude(onboarding_status=OnboardingStatus.APPROVED)
        return queryset

    def get_serializer_class(self):
        if self.request.method == "POST":
            return AdminProviderCreateSerializer
        return AdminProviderSerializer

    def create(self, request, *args, **kwargs):
        serializer = AdminProviderCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        provider = serializer.save()
        return Response(
            AdminProviderSerializer(provider).data,
            status=status.HTTP_201_CREATED,
        )


class AdminProviderDetailAPIView(RetrieveUpdateDestroyAPIView):
    """Admin: retrieve/update/remove a single provider."""

    permission_classes = [IsAdmin]
    serializer_class = AdminProviderSerializer
    queryset = Provider.objects.select_related("user").all()

    def destroy(self, request, *args, **kwargs):
        """Refuse to delete a provider whose deletion would erase history.

        ``DoctorProfile.provider`` and ``Appointment.doctor`` are both
        ``CASCADE``, so deleting a doctor's provider row takes every
        consultation with it — the exact loss ``AdminDoctorDetailAPIView``
        refuses. This endpoint had no guard at all, and the dashboard's dialog
        described it as a loss of access, so removing a partner from
        ``/partners`` silently destroyed clinical records that the same
        deletion from ``/doctors`` correctly refused.

        Orders are safe: ``Order.assigned_provider`` is ``SET_NULL``.
        """
        provider = self.get_object()
        booked = Appointment.objects.filter(doctor__provider=provider).count()
        if booked:
            return Response(
                {
                    "detail": (
                        f"{provider.name} has {booked} appointment(s). Deleting "
                        f"them would erase that consultation history. Set them "
                        f"offline instead."
                    ),
                },
                status=status.HTTP_409_CONFLICT,
            )
        return super().destroy(request, *args, **kwargs)


class SendOTPAPIView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request):
        phone = request.data.get("phone")
        if find_user_by_phone(phone) is None:
            return Response(
                {"detail": "This number is not registered as a Docatho partner. Ask the Docatho team to onboard it, then try again."},
                status=status.HTTP_404_NOT_FOUND,
            )
        otp_value = generate_otp()
        otp_obj, _ = PhoneOtp.objects.get_or_create(
            phone_number=phone,
            defaults={"otp": otp_value},
        )
        otp_obj.refresh_code(otp_value)
        return Response({"detail": "OTP sent"}, status=status.HTTP_200_OK)


class VerifyOTPAPIView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request):
        phone = request.data.get("phone")
        otp = request.data.get("otp")

        try:
            otp_obj = PhoneOtp.objects.get(phone_number=phone)
        except PhoneOtp.DoesNotExist:
            return Response(
                {"detail": "OTP not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        user = find_user_by_phone(phone)
        if user is None:
            return Response(
                {"detail": "This number is not registered as a Docatho partner. Ask the Docatho team to onboard it, then try again."},
                status=status.HTTP_404_NOT_FOUND,
            )

        if otp_obj.otp == otp:
            return Response(
                {
                    "detail": "OTP verified",
                    "token": Token.objects.get_or_create(user=user)[0].key,
                },
                status=status.HTTP_200_OK,
            )
        return Response({"detail": "Invalid OTP"}, status=status.HTTP_400_BAD_REQUEST)


#: The pharmacy dashboard's three tabs, as sets of order statuses.
CHEMIST_BUCKETS = {
    "new": [Order.Status.PLACED],
    "in_progress": [
        Order.Status.APPROVED,
        Order.Status.CONFIRMED,
        Order.Status.PROCESSING,
        Order.Status.PACKED,
        Order.Status.OUT_FOR_DELIVERY,
    ],
    "completed": [Order.Status.DELIVERED],
}


class ChemistOrderListAPIView(ListAPIView):
    """Incoming/assigned order queue for the current provider (EP-06).

    ``?bucket=`` narrows to one of the dashboard's three tabs. The app used to
    ask for every order and keep the in-progress ones out of the page it got
    back, which showed whatever of those ten rows happened to be in progress and
    then reported the unfiltered total beside the tab.

    Every response carries ``counts`` for all three buckets, because the design
    puts a number on each tab and only one of them can be the page's own total.
    """

    permission_classes = [IsProvider]
    pagination_class = GenericPaginationClass
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ["status"]
    serializer_class = AdminOrderSerializer

    def _provider_orders(self):
        provider = _provider_for(self.request.user)
        return Order.objects.filter(assigned_provider=provider)

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Order.objects.none()
        queryset = self._provider_orders().order_by("-placed_at")
        statuses = CHEMIST_BUCKETS.get(self.request.query_params.get("bucket", ""))
        if statuses:
            queryset = queryset.filter(status__in=statuses)
        return queryset

    def list(self, request, *args, **kwargs):
        response = super().list(request, *args, **kwargs)
        if getattr(self, "swagger_fake_view", False):
            return response
        all_orders = self._provider_orders()
        response.data["counts"] = {
            name: all_orders.filter(status__in=statuses).count()
            for name, statuses in CHEMIST_BUCKETS.items()
        }
        return response


class ChemistOrderUpdateAPIView(APIView):
    """Provider updates the fulfilment status of one of their orders (EP-06)."""

    permission_classes = [IsProvider]

    def patch(self, request, pk):
        provider = _provider_for(request.user)
        order = Order.objects.filter(pk=pk, assigned_provider=provider).first()
        if order is None:
            return Response(
                {"detail": "Order not found or not assigned to you."},
                status=status.HTTP_404_NOT_FOUND,
            )
        serializer = UpdateOrderStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        new_status = serializer.validated_data["status"]
        if new_status not in PROVIDER_ALLOWED_STATUSES:
            return Response(
                {"detail": f"Providers cannot set status '{new_status}'."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        serializer.apply_dispatch_fields(order)
        try:
            order.update_status(
                new_status=new_status,
                notes=serializer.validated_data.get("notes"),
            )
        except ValueError as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        _notify_status_change(order)
        return Response(
            AdminOrderSerializer(order, context={"request": request}).data,
            status=status.HTTP_200_OK,
        )


class OrderDetailAPIView(APIView):
    """Provider views one of their assigned orders."""

    permission_classes = [IsProvider]

    def get(self, request, pk):
        provider = _provider_for(request.user)
        order = Order.objects.filter(pk=pk, assigned_provider=provider).first()
        if order is None:
            return Response(
                {"detail": "Order not found or not assigned to you."},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(
            AdminOrderSerializer(order, context={"request": request}).data,
            status=status.HTTP_200_OK,
        )


class OrderInvoiceAPIView(APIView):
    """Provider downloads the invoice PDF for one of their assigned orders."""

    permission_classes = [IsProvider]

    def get(self, request, pk):
        from docatho_backend.orders.invoices import get_or_create_invoice

        provider = _provider_for(request.user)
        order = Order.objects.filter(pk=pk, assigned_provider=provider).first()
        if order is None:
            return Response(
                {"detail": "Order not found or not assigned to you."},
                status=status.HTTP_404_NOT_FOUND,
            )
        invoice = get_or_create_invoice(order)
        return FileResponse(
            invoice.pdf.open("rb"),
            as_attachment=True,
            filename=f"{invoice.invoice_number}.pdf",
        )


class UserDetailAPIView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        return Response(
            UserSerializer(request.user).data,
            status=status.HTTP_200_OK,
        )


class ProviderProfileAPIView(APIView):
    """GET/PATCH the current provider's profile."""

    permission_classes = [IsProvider]

    def get(self, request):
        provider = _provider_for(request.user)
        return Response(ProviderSerializer(provider).data)

    def patch(self, request):
        provider = _provider_for(request.user)
        serializer = ProviderSerializer(provider, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


class ProviderBankAPIView(APIView):
    """GET/PATCH the current provider's bank/payout details (EP-07)."""

    permission_classes = [IsProvider]

    def get(self, request):
        provider = _provider_for(request.user)
        return Response(ProviderBankSerializer(provider).data)

    def patch(self, request):
        provider = _provider_for(request.user)
        serializer = ProviderBankSerializer(provider, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


class ProviderEarningsAPIView(APIView):
    """The current provider's earnings (EP-07), and the "My Earnings" screen.

    The aggregate keys are the original contract and are unchanged. The three
    added blocks are what the design shows above them: what this week came to,
    when the next payout lands and into which account, and the individual lines
    that add up to it — a partner reconciling a bank transfer needs the rows,
    not a total that cannot be checked.
    """

    permission_classes = [IsProvider]

    def get(self, request):
        provider = _provider_for(request.user)
        earned = (
            Order.objects.filter(assigned_provider=provider)
            .filter(REVENUE_Q)
            .aggregate(
                total_orders=Count("id"),
                gross=Coalesce(Sum("total"), ZERO),
                commission=Coalesce(Sum("commission_amount"), ZERO),
                payout=Coalesce(Sum("provider_earning"), ZERO),
            )
        )
        # Payout still owed for assigned orders not yet counted as revenue.
        pending = (
            Order.objects.filter(assigned_provider=provider)
            .exclude(REVENUE_Q)
            .exclude(status__in=Order.STOCK_RELEASING_STATUSES)
            .aggregate(payout=Coalesce(Sum("provider_earning"), ZERO))
        )
        lines = earnings_lines(provider)
        return Response(
            {
                "total_orders": earned["total_orders"],
                "gross": earned["gross"],
                "commission": earned["commission"],
                "payout": earned["payout"],
                "pending_payout": pending["payout"],
                "week_total": week_total(lines),
                "next_payout": next_payout(provider, pending["payout"], lines),
                "lines": lines,
            },
        )
