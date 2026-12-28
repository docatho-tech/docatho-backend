"""DRF views for Phase 1 healthcare: doctors, diagnostics, AI, admin."""

from __future__ import annotations

import contextlib
import json
import math
from datetime import timedelta
from decimal import Decimal

from django.db import IntegrityError
from django.db import transaction
from django.db.models import Count
from django.db.models import ExpressionWrapper
from django.db.models import F
from django.db.models import FloatField
from django.db.models import Max
from django.db.models import Q
from django.db.models import Value
from django.db.models.functions import Cast
from django.db.models.functions import Power
from django.db.models.functions import Sqrt
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import filters
from rest_framework import permissions
from rest_framework import serializers
from rest_framework import status
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import MethodNotAllowed
from rest_framework.generics import ListAPIView
from rest_framework.generics import RetrieveUpdateDestroyAPIView
from rest_framework.parsers import FormParser
from rest_framework.parsers import JSONParser
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from docatho_backend.healthcare.ai_service import ALLOWED_ATTACHMENT_MIME
from docatho_backend.healthcare.ai_service import ALLOWED_AUDIO_MIME
from docatho_backend.healthcare.ai_service import MAX_ATTACHMENT_BYTES
from docatho_backend.healthcare.ai_service import MAX_MESSAGE_CHARS
from docatho_backend.healthcare.ai_service import HealthcareAIService
from docatho_backend.healthcare.appointment_payments import confirm_appointment_payment
from docatho_backend.healthcare.appointment_payments import create_appointment_checkout
from docatho_backend.healthcare.appointment_payments import is_free_appointment
from docatho_backend.healthcare.appointment_payments import settle_free_appointment
from docatho_backend.healthcare.auto_accept import auto_accept_deadline
from docatho_backend.healthcare.auto_accept import auto_accept_overdue
from docatho_backend.healthcare.dashboard_stats import build_dashboard_stats
from docatho_backend.healthcare.doctor_search import parse_doctor_query
from docatho_backend.healthcare.models import AIChatMessage
from docatho_backend.healthcare.models import AIChatSession
from docatho_backend.healthcare.models import Appointment
from docatho_backend.healthcare.models import AppointmentPaymentStatus
from docatho_backend.healthcare.models import AppointmentStatus
from docatho_backend.healthcare.models import BlockedDate
from docatho_backend.healthcare.models import ConsultationMessage
from docatho_backend.healthcare.models import ConsultationMessageKind
from docatho_backend.healthcare.models import ConsultationMode
from docatho_backend.healthcare.models import ContentPage
from docatho_backend.healthcare.models import DiagnosticBooking
from docatho_backend.healthcare.models import DiagnosticBookingKind
from docatho_backend.healthcare.models import DiagnosticBookingStatus
from docatho_backend.healthcare.models import DiagnosticPackage
from docatho_backend.healthcare.models import DiagnosticTest
from docatho_backend.healthcare.models import DiagnosticTestCategory
from docatho_backend.healthcare.models import DoctorAvailability
from docatho_backend.healthcare.models import DoctorProfile
from docatho_backend.healthcare.models import MedicalSpecialty
from docatho_backend.healthcare.models import MedicineReminder
from docatho_backend.healthcare.models import ProviderAvailability
from docatho_backend.healthcare.models import Qualification
from docatho_backend.healthcare.models import SavedDoctor
from docatho_backend.healthcare.models import SupportTicket
from docatho_backend.healthcare.models import VerificationStatus
from docatho_backend.healthcare.models import WishlistItem
from docatho_backend.healthcare.models import booked_slots
from docatho_backend.healthcare.models import slot_is_taken
from docatho_backend.healthcare.private_media import signed_url
from docatho_backend.healthcare.private_media import stored_file_url
from docatho_backend.healthcare.video import consultation_chat_is_open
from docatho_backend.healthcare.video import doctor_opened_thread
from docatho_backend.healthcare.video import mint_video_token
from docatho_backend.healthcare.video import patient_can_join_video
from docatho_backend.healthcare.video import provider_can_join_video
from docatho_backend.masters.buckets import APPOINTMENT_BUCKETS
from docatho_backend.masters.buckets import BOOKING_BUCKETS
from docatho_backend.masters.buckets import TICKET_BUCKETS
from docatho_backend.masters.buckets import apply_bucket
from docatho_backend.masters.permissions import IsAdmin
from docatho_backend.masters.permissions import IsCustomer
from docatho_backend.masters.permissions import IsProvider
from docatho_backend.masters.permissions import ReadOnlyOrAdmin
from docatho_backend.masters.permissions import is_provider
from docatho_backend.notifications.models import NotificationType
from docatho_backend.notifications.services import notify
from docatho_backend.orders.models import Prescription
from docatho_backend.orders.paginators import GenericPaginationClass
from docatho_backend.providers.enums import ProviderType
from docatho_backend.providers.models import OnboardingStatus
from docatho_backend.providers.models import Provider
from docatho_backend.users.models import User


class MedicalSpecialtySerializer(serializers.ModelSerializer):
    class Meta:
        model = MedicalSpecialty
        fields = ("id", "name", "icon_url", "is_active")


class DoctorListSerializer(serializers.ModelSerializer):
    provider_id = serializers.IntegerField(source="provider.id", read_only=True)
    name = serializers.CharField(source="provider.name", read_only=True)
    specialty = serializers.CharField(source="provider.specialty", read_only=True)
    specialties = MedicalSpecialtySerializer(many=True, read_only=True)
    # Only the list annotates `distance` (from `?lat=&lng=`); elsewhere null.
    distance_km = serializers.SerializerMethodField()

    class Meta:
        model = DoctorProfile
        fields = (
            "id",
            "provider_id",
            "name",
            "specialty",
            "specialties",
            "biography",
            "qualifications",
            "qualifications_ug",
            "qualifications_pg",
            "experience_years",
            "languages",
            "fee_online",
            "fee_in_clinic",
            "fee_home_visit",
            "consultation_modes",
            "rating_avg",
            "review_count",
            "clinic_name",
            "clinic_city",
            "profile_picture",
            "is_online",
            "is_verified",
            "verification_status",
            "distance_km",
        )

    def get_distance_km(self, obj) -> float | None:
        value = getattr(obj, "distance", None)
        return round(value, 1) if value is not None else None


class DoctorDetailSerializer(DoctorListSerializer):
    class Meta(DoctorListSerializer.Meta):
        fields = DoctorListSerializer.Meta.fields + (
            "clinic_address",
            "clinic_latitude",
            "clinic_longitude",
            "clinic_images",
        )


class AppointmentSerializer(serializers.ModelSerializer):
    doctor_name = serializers.CharField(source="doctor.provider.name", read_only=True)
    doctor_id = serializers.IntegerField(source="doctor.id", read_only=True)
    patient_name = serializers.CharField(source="patient.name", read_only=True)
    # The provider app's patient card shows "28 y • Female" with a photo and
    # rings or navigates from the same card, so all five travel with the
    # appointment rather than costing a second round trip per row.
    patient_age = serializers.IntegerField(source="patient.age", read_only=True)
    patient_gender = serializers.CharField(source="patient.gender", read_only=True)
    patient_photo = serializers.CharField(
        source="patient.profile_picture",
        read_only=True,
    )
    patient_phone = serializers.SerializerMethodField()
    patient_address = serializers.SerializerMethodField()
    total_payable = serializers.SerializerMethodField()
    previous_consultations = serializers.SerializerMethodField()
    auto_accept_at = serializers.SerializerMethodField()
    can_join_video = serializers.SerializerMethodField()
    requires_payment = serializers.SerializerMethodField()
    prescription = serializers.SerializerMethodField()

    def get_prescription(self, obj):
        """The e-prescription for this consultation, once one exists.

        Carried on the appointment rather than fetched from its own endpoint:
        every client that can see the appointment may see its prescription —
        the patient included — and the patient has no other way in.
        """
        from docatho_backend.healthcare.prescription_api import (
            AppointmentPrescriptionSerializer,
        )

        record = getattr(obj, "prescription", None)
        if record is None:
            return None
        return AppointmentPrescriptionSerializer(record, context=self.context).data

    class Meta:
        model = Appointment
        fields = (
            "id",
            "doctor",
            "doctor_id",
            "doctor_name",
            "patient_name",
            "patient_age",
            "patient_gender",
            "patient_photo",
            "patient_phone",
            "patient_address",
            "platform_fee",
            "total_payable",
            "previous_consultations",
            "auto_accept_at",
            "scheduled_at",
            "consultation_mode",
            "status",
            "fee",
            "payment_method",
            "payment_status",
            "paid_at",
            "video_room_id",
            "video_started_at",
            "video_ended_at",
            "recording_url",
            "can_join_video",
            "requires_payment",
            "symptoms",
            "notes",
            "prescription_notes",
            "prescription",
            "patient_rating",
            "patient_feedback",
            "completed_at",
            "cancellation_reason",
            "created_at",
        )
        read_only_fields = (
            "id",
            "status",
            "cancellation_reason",
            "fee",
            "payment_status",
            "paid_at",
            "video_room_id",
            "video_started_at",
            "video_ended_at",
            "recording_url",
            "prescription_notes",
            "completed_at",
            "created_at",
        )

    def get_auto_accept_at(self, obj: Appointment):
        """When this request gets accepted for the doctor, if they don't answer.

        Null once it has been answered — a countdown on a confirmed appointment
        would be counting down to nothing.
        """
        if obj.status != AppointmentStatus.PENDING:
            return None
        return auto_accept_deadline(obj.created_at)

    def get_patient_phone(self, obj: Appointment) -> str:
        return str(obj.patient.phone or "")

    def get_patient_address(self, obj: Appointment) -> str:
        address = obj.patient.address
        if address is None:
            return ""
        parts = [
            address.address_line1,
            address.address_line2,
            address.landmark,
            address.city,
        ]
        return ", ".join(p for p in parts if p)

    def get_total_payable(self, obj: Appointment) -> str:
        """Consultation fee plus the platform's cut — what the patient pays.

        Summed here rather than in each client: three apps render this line and
        two of them would round it differently.
        """
        return str(obj.fee + obj.platform_fee)

    def get_previous_consultations(self, obj: Appointment) -> list[dict]:
        """This patient's last few completed consultations, with any doctor.

        The provider app shows them on the appointment detail so the doctor can
        see who has already seen this patient. Capped at five: it is context on
        a card, not a medical history screen.

        Only the detail views ask for it. Lists pass no flag and get an empty
        list, because filling it there is one extra query per row for something
        no list renders.
        """
        if not self.context.get("with_history"):
            return []
        past = (
            Appointment.objects.filter(
                patient_id=obj.patient_id,
                status=AppointmentStatus.COMPLETED,
            )
            .exclude(pk=obj.pk)
            .select_related("doctor__provider")
            .order_by("-scheduled_at")[:5]
        )
        return [
            {
                "id": appointment.pk,
                "doctor_name": appointment.doctor.provider.name,
                "doctor_specialty": appointment.doctor.provider.specialty,
                "doctor_photo": appointment.doctor.profile_picture,
                "scheduled_at": appointment.scheduled_at,
            }
            for appointment in past
        ]

    def get_can_join_video(self, obj: Appointment) -> bool:
        request = self.context.get("request")
        if request and is_provider(request.user):
            return provider_can_join_video(obj)
        return patient_can_join_video(obj)

    def get_requires_payment(self, obj: Appointment) -> bool:
        return (
            obj.consultation_mode == ConsultationMode.ONLINE
            and obj.payment_status != AppointmentPaymentStatus.PAID
            and obj.status
            not in (
                AppointmentStatus.CANCELLED,
                AppointmentStatus.REJECTED,
                AppointmentStatus.COMPLETED,
                # Nothing happened, so nothing is owed — asking a patient to
                # pay for a consultation nobody attended is the bug.
                AppointmentStatus.NO_SHOW,
            )
        )


class AdminAppointmentSerializer(AppointmentSerializer):
    """Staff view of an appointment.

    `status` is unlocked so support can confirm, complete or reject on a
    patient's behalf; the patient-facing serializer keeps it read-only so a
    customer cannot mark their own consultation completed.

    The extra read-only fields are what the admin queue's columns are: the
    city a consultation belongs to, who to ring, and the doctor's specialty.
    They are on the staff serializer only — a patient listing their own
    appointments has no business receiving the doctor's contact details.
    """

    patient_id = serializers.IntegerField(source="patient.id", read_only=True)
    patient_phone = serializers.CharField(source="patient.phone", read_only=True)
    doctor_specialty = serializers.CharField(
        source="doctor.provider.specialty",
        read_only=True,
    )
    doctor_picture = serializers.CharField(
        source="doctor.profile_picture",
        read_only=True,
    )
    doctor_phone = serializers.CharField(
        source="doctor.provider.user.phone",
        read_only=True,
    )
    city = serializers.CharField(source="doctor.clinic_city", read_only=True)
    prescription_url = serializers.SerializerMethodField()
    message_count = serializers.SerializerMethodField()

    def get_prescription_url(self, obj):
        """
        The patient's most recent prescription document.

        `Prescription` is not linked to an appointment — it is uploaded at
        pharmacy checkout — so this is the latest one on file rather than a
        claim that it came out of this consultation.
        """
        prescription = obj.patient.prescriptions.order_by("-created_at").first()
        if prescription is None:
            return ""
        return stored_file_url(prescription.image, self.context.get("request"))

    def get_message_count(self, obj):
        return obj.messages.count()

    class Meta(AppointmentSerializer.Meta):
        fields = AppointmentSerializer.Meta.fields + (
            "patient_id",
            "patient_phone",
            "doctor_specialty",
            "doctor_picture",
            "doctor_phone",
            "city",
            "prescription_url",
            "message_count",
        )
        read_only_fields = tuple(
            field
            for field in AppointmentSerializer.Meta.read_only_fields
            if field != "status"
        )


# How far either side of "now" a `scheduled_at` may be and still count as an
# instant consultation. Past covers the round trip and a slow phone; ahead
# covers a patient who reads the checkout screen before paying.
INSTANT_GRACE_PAST = timedelta(minutes=2)
INSTANT_GRACE_AHEAD = timedelta(minutes=15)


class AppointmentCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Appointment
        fields = (
            "doctor",
            "scheduled_at",
            "consultation_mode",
            "symptoms",
            "payment_method",
        )

    def validate(self, attrs):
        doctor = attrs["doctor"]
        if not doctor.is_verified:
            raise serializers.ValidationError({"doctor": "Doctor not verified."})
        mode = attrs["consultation_mode"]
        offered = doctor.consultation_modes or []
        if offered and mode not in offered:
            raise serializers.ValidationError(
                {"consultation_mode": "This doctor does not offer that mode."},
            )
        fee_map = {
            ConsultationMode.ONLINE: doctor.fee_online,
            ConsultationMode.IN_CLINIC: doctor.fee_in_clinic,
            ConsultationMode.HOME_VISIT: doctor.fee_home_visit,
        }
        if mode not in fee_map:
            # Falling back to the online fee here used to be how an unknown mode
            # was priced — a home visit charged at the video rate.
            raise serializers.ValidationError(
                {"consultation_mode": "Unknown consultation mode."},
            )
        attrs["fee"] = fee_map[mode]
        self._validate_slot(doctor, attrs["scheduled_at"], mode)
        return attrs

    @staticmethod
    def _js_weekday(local_dt) -> int:
        """`DoctorAvailability.day_of_week` is JavaScript's ``getDay()``.

        Sunday is 0 there; Python's ``weekday()`` starts at Monday, so using it
        directly would read every slot one day early.
        """
        return (local_dt.weekday() + 1) % 7

    @staticmethod
    def _is_instant(doctor, scheduled_at, mode) -> bool:
        """An online consultation starting now, with the doctor online for it.

        The product sells "Instant Consultation, starting now", but the two
        checks below only ever described a *scheduled* slot: "now" is in the
        past by the time the request lands, and now is usually outside the
        doctor's published hours. So every instant consultation 400d at the Pay
        button. The doctor's own `is_online` toggle is the authority here — it
        is what the patient app keys the "Available for Instant consultation"
        badge off — and it supersedes the published window, which is what a
        live toggle is for. The grace window is wide enough for a slow phone
        and a user who sits on the checkout screen, and narrow enough that it
        cannot be used to book a real slot outside the doctor's hours.
        """
        if mode != ConsultationMode.ONLINE or not doctor.is_online:
            return False
        now = timezone.now()
        return (
            now - INSTANT_GRACE_PAST <= scheduled_at <= now + INSTANT_GRACE_AHEAD
        )

    def _validate_slot(self, doctor, scheduled_at, mode):
        """Refuse a time the doctor never offered.

        None of this was checked before: a patient could book 03:00 on a Sunday,
        take a slot another patient already had, or book a doctor who was on
        leave. The availability screen in the partner app wrote hours that
        nothing read.
        """
        instant = self._is_instant(doctor, scheduled_at, mode)
        if not instant and scheduled_at <= timezone.now():
            raise serializers.ValidationError(
                {"scheduled_at": "Pick a time in the future."},
            )

        local = timezone.localtime(scheduled_at)
        if doctor.blocked_dates.filter(date=local.date()).exists():
            raise serializers.ValidationError(
                {"scheduled_at": "The doctor is not available on that date."},
            )

        # The friendly answer. It can still lose a race — two requests can both
        # read a free slot — which is what the unique constraint on
        # (doctor, scheduled_at) and the IntegrityError handling in `create`
        # are for. Same `slot_is_taken` the booked-slot list uses, so the two
        # cannot disagree about what "taken" means.
        if slot_is_taken(doctor, scheduled_at):
            raise serializers.ValidationError(
                {"scheduled_at": "That slot is already booked."},
            )

        # An instant consultation is the doctor saying "I am free right now",
        # which is exactly the claim the published window cannot make. The
        # blocked-date and taken-slot checks above still stand.
        if instant:
            return

        active = doctor.availability_slots.filter(is_active=True)
        # A doctor who has never opened the availability screen has no hours at
        # all. Enforcing the window on them would take every such doctor off the
        # market, so an empty schedule still means "bookable", as before.
        if not active.exists():
            return

        at = local.time()
        within = any(
            slot.start_time <= at < slot.end_time
            for slot in active.filter(
                consultation_mode=mode,
                day_of_week=self._js_weekday(local),
            )
        )
        if not within:
            raise serializers.ValidationError(
                {"scheduled_at": "The doctor has no hours for that mode at that time."},
            )

    def create(self, validated_data):
        validated_data["patient"] = self.context["request"].user
        if validated_data.get("consultation_mode") == ConsultationMode.ONLINE:
            if validated_data.get("payment_method") in ("", "pay_at_clinic", "cod"):
                validated_data["payment_method"] = "online"
        try:
            # Savepoint: ATOMIC_REQUESTS wraps the whole request, and an
            # IntegrityError poisons the transaction it was raised in — without
            # this the 400 below could not be written.
            with transaction.atomic():
                return super().create(validated_data)
        except IntegrityError:
            # The loser of a slot race. A 500 is what this used to be.
            raise serializers.ValidationError(
                {"scheduled_at": "That slot was just taken. Pick another time."},
            ) from None


class DiagnosticTestCategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = DiagnosticTestCategory
        fields = ("id", "name", "icon_url", "is_active")


class DiagnosticTestSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(
        source="category.name",
        read_only=True,
        default=None,
    )
    provider_name = serializers.CharField(
        source="provider.name",
        read_only=True,
        default=None,
    )
    discount_percent = serializers.IntegerField(read_only=True)

    class Meta:
        model = DiagnosticTest
        fields = (
            "id",
            "name",
            "category",
            "category_name",
            "provider",
            "provider_name",
            "description",
            "price",
            "mrp",
            "discount_percent",
            "sample_type",
            "preparation_instructions",
            "images",
            # The test row on the centre screen reads "LAB-CT · Reports within
            # 1 day · Home sample available". All three were on the model and
            # none were serialized, which is why HealthMark's turnaround is
            # sitting in `description` as prose.
            "code",
            "turnaround",
            "home_sample_available",
            "is_active",
            "test_kind",
        )

    def validate(self, attrs):
        return _validate_list_price(attrs, self.instance)


def _validate_list_price(attrs, instance):
    """An MRP below the price is a discount that reads as a markup."""
    price = attrs.get("price", getattr(instance, "price", None))
    mrp = attrs.get("mrp", getattr(instance, "mrp", None))
    if price is not None and mrp is not None and mrp < price:
        raise serializers.ValidationError(
            {"mrp": "MRP cannot be lower than the price."},
        )
    return attrs


class DiagnosticPackageSerializer(serializers.ModelSerializer):
    test_ids = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=DiagnosticTest.objects.all(),
        source="tests",
        write_only=True,
    )
    tests = DiagnosticTestSerializer(many=True, read_only=True)
    provider_name = serializers.CharField(
        source="provider.name",
        read_only=True,
        default=None,
    )
    discount_percent = serializers.IntegerField(read_only=True)
    tests_total = serializers.SerializerMethodField()

    class Meta:
        model = DiagnosticPackage
        fields = (
            "id",
            "name",
            "provider",
            "provider_name",
            "description",
            "tests",
            "test_ids",
            "price",
            "mrp",
            "discount_percent",
            "tests_total",
            "preparation_instructions",
            "images",
            "is_active",
        )

    def get_tests_total(self, obj) -> str:
        """What the same tests cost bought separately — the saving, priced."""
        return str(sum((test.price for test in obj.tests.all()), Decimal("0")))

    def validate_test_ids(self, tests):
        # A pack of one is a test with a second price, and two rows that
        # disagree about what a thing costs is the bug that follows.
        if len(tests) < 2:
            raise serializers.ValidationError("A package needs at least two tests.")
        return tests

    def validate(self, attrs):
        return _validate_list_price(attrs, self.instance)


class DiagnosticBookingSerializer(serializers.ModelSerializer):
    test_ids = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=DiagnosticTest.objects.filter(is_active=True),
        source="tests",
        write_only=True,
    )
    tests = DiagnosticTestSerializer(many=True, read_only=True)
    package_ids = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=DiagnosticPackage.objects.filter(is_active=True),
        source="packages",
        write_only=True,
        required=False,
    )
    packages = DiagnosticPackageSerializer(many=True, read_only=True)
    patient_name = serializers.CharField(source="patient.name", read_only=True)
    patient_phone = serializers.CharField(source="patient.phone", read_only=True)
    # The centre's booking card shows the patient the same way the doctor's
    # does — "28 y • Female" beside a photo.
    patient_age = serializers.IntegerField(source="patient.age", read_only=True)
    patient_gender = serializers.CharField(source="patient.gender", read_only=True)
    patient_photo = serializers.CharField(
        source="patient.profile_picture",
        read_only=True,
    )
    center_name = serializers.CharField(
        source="center.name", read_only=True, default=""
    )
    center_logo = serializers.CharField(
        source="center.logo_url",
        read_only=True,
        default="",
    )
    # The centre's city, not the patient's: the queues are worked per city and
    # the row names the lab the sample goes to.
    city = serializers.CharField(source="center.city", read_only=True, default="")
    test_count = serializers.SerializerMethodField()
    auto_accept_at = serializers.SerializerMethodField()
    reports = serializers.SerializerMethodField()

    def get_reports(self, obj) -> list[str]:
        """Signed per read.

        A lab report is a named patient's results, so new ones are stored as
        `private:<key>` references and get a short-lived URL here. Entries
        written before that are plain public URLs and pass through unchanged.
        """
        return [signed_url(ref) for ref in (obj.reports or [])]

    def get_test_count(self, obj):
        return obj.tests.count()

    def get_auto_accept_at(self, obj):
        """When an unanswered booking gets accepted for the centre. See
        `auto_accept.py` — null once someone has answered it."""
        if obj.status != DiagnosticBookingStatus.REQUESTED:
            return None
        return auto_accept_deadline(obj.created_at)

    class Meta:
        model = DiagnosticBooking
        fields = (
            "id",
            "center",
            "center_name",
            "center_logo",
            "city",
            "tests",
            "test_ids",
            "test_count",
            "packages",
            "package_ids",
            "kind",
            "visit_type",
            "status",
            "scheduled_date",
            "scheduled_time",
            "total_amount",
            "patient_address",
            "notes",
            "reports",
            "auto_accept_at",
            "created_at",
            "patient_name",
            "patient_phone",
            "patient_age",
            "patient_gender",
            "patient_photo",
        )
        # `reports` is not listed: it is a declared method field above, and DRF
        # refuses a field that is both.
        read_only_fields = ("id", "status", "total_amount", "created_at")

    def validate(self, attrs):
        # Only on create: an admin PATCHing a status sends neither list, and
        # refusing that would make every status change a 400.
        if (
            self.instance is None
            and not attrs.get("tests")
            and not attrs.get("packages")
        ):
            raise serializers.ValidationError(
                "Choose at least one test or package to book.",
            )
        return attrs

    def create(self, validated_data):
        tests = validated_data.pop("tests", [])
        packages = validated_data.pop("packages", [])
        validated_data["patient"] = self.context["request"].user
        center = validated_data.get("center")
        if center is not None:
            validated_data["kind"] = _booking_kind_for_provider(center)
        booking = DiagnosticBooking.objects.create(**validated_data)

        # A package is charged at its own price, not the sum of its parts —
        # that discount is the whole point of selling one. Its tests are still
        # written onto the booking so the lab knows what to run, and are not
        # charged twice if the patient also picked one of them separately.
        package_tests = [test for package in packages for test in package.tests.all()]
        booked_tests = {test.id: test for test in [*tests, *package_tests]}
        priced_separately = [
            test for test in tests if test.id not in {t.id for t in package_tests}
        ]

        if packages:
            booking.packages.set(packages)
        if booked_tests:
            booking.tests.set(booked_tests.values())

        booking.total_amount = sum(
            (test.price for test in priced_separately),
            Decimal("0"),
        ) + sum((package.price for package in packages), Decimal("0"))
        booking.save(update_fields=["total_amount"])
        return booking


class MedicineReminderSerializer(serializers.ModelSerializer):
    class Meta:
        model = MedicineReminder
        fields = (
            "id",
            "medicine",
            "medicine_name",
            "dosage",
            "reminder_times",
            "is_active",
            "start_date",
            "end_date",
            "created_at",
        )
        read_only_fields = ("id", "created_at")

    def create(self, validated_data):
        validated_data["user"] = self.context["request"].user
        return super().create(validated_data)


class WishlistSerializer(serializers.ModelSerializer):
    medicine_name = serializers.CharField(source="medicine.name", read_only=True)
    medicine_price = serializers.DecimalField(
        source="medicine.price",
        max_digits=10,
        decimal_places=2,
        read_only=True,
    )

    class Meta:
        model = WishlistItem
        fields = ("id", "medicine", "medicine_name", "medicine_price", "created_at")
        read_only_fields = ("id", "created_at")

    def create(self, validated_data):
        validated_data["user"] = self.context["request"].user
        return super().create(validated_data)


class SupportTicketSerializer(serializers.ModelSerializer):
    """
    A ticket as the reporter sees it.

    ``priority`` is read-only here on purpose: it is triage, and a reporter
    who could set their own would set every ticket to High. The admin
    viewset swaps in a serializer that can write it.
    """

    reporter_name = serializers.CharField(source="user.name", read_only=True)
    reporter_phone = serializers.CharField(source="user.phone", read_only=True)

    class Meta:
        model = SupportTicket
        fields = (
            "id",
            "subject",
            "description",
            "status",
            "priority",
            "attachments",
            "about_provider",
            "assigned_to",
            "reporter_name",
            "reporter_phone",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "status",
            "priority",
            "assigned_to",
            "reporter_name",
            "reporter_phone",
            "created_at",
            "updated_at",
        )

    def create(self, validated_data):
        validated_data["user"] = self.context["request"].user
        return super().create(validated_data)


class ContentPageSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContentPage
        fields = ("id", "page_type", "title", "body", "is_published", "sort_order")


class DoctorAvailabilitySerializer(serializers.ModelSerializer):
    class Meta:
        model = DoctorAvailability
        fields = (
            "id",
            "day_of_week",
            "start_time",
            "end_time",
            "consultation_mode",
            "is_active",
        )

    def validate(self, attrs):
        # PATCH sends one field at a time, so the other end of the range is
        # whatever is already stored.
        start = attrs.get("start_time") or getattr(self.instance, "start_time", None)
        end = attrs.get("end_time") or getattr(self.instance, "end_time", None)
        if start and end and start >= end:
            raise serializers.ValidationError(
                {"end_time": "The end of a slot must be after its start."},
            )
        day = attrs.get("day_of_week", getattr(self.instance, "day_of_week", None))
        if day is not None and not 0 <= day <= 6:
            raise serializers.ValidationError(
                {"day_of_week": "Day must be 0 (Sunday) to 6 (Saturday)."},
            )
        return attrs


class ProviderDoctorProfileSerializer(serializers.ModelSerializer):
    provider_name = serializers.CharField(source="provider.name", read_only=True)

    class Meta:
        model = DoctorProfile
        fields = (
            "id",
            "provider_name",
            "biography",
            "qualifications",
            "experience_years",
            "languages",
            "fee_online",
            "fee_in_clinic",
            "fee_home_visit",
            "consultation_modes",
            "medical_reg_no",
            "clinic_name",
            "clinic_address",
            "clinic_city",
            "is_online",
            "auto_accept_appointments",
            "verification_status",
            "is_verified",
        )
        read_only_fields = ("verification_status", "is_verified")


class AdminDoctorSerializer(serializers.ModelSerializer):
    provider_id = serializers.IntegerField(source="provider.id", read_only=True)
    name = serializers.CharField(source="provider.name", read_only=True)
    phone = serializers.CharField(source="provider.user.phone", read_only=True)
    email = serializers.CharField(source="provider.user.email", read_only=True)
    specialty = serializers.CharField(source="provider.specialty", read_only=True)
    last_active_at = serializers.DateTimeField(
        source="provider.user.last_active_at",
        read_only=True,
    )
    # Annotated by the list view. Counting per row in the serializer would be
    # one query per doctor, which is what the annotation exists to avoid.
    consultation_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = DoctorProfile
        fields = (
            "id",
            "provider_id",
            "name",
            "phone",
            "email",
            "specialty",
            "profile_picture",
            "verification_status",
            "is_verified",
            "is_online",
            "experience_years",
            "clinic_name",
            "clinic_city",
            "rating_avg",
            "review_count",
            "consultation_count",
            "last_active_at",
            "created_at",
        )


class AdminPatientSerializer(serializers.ModelSerializer):
    appointment_count = serializers.IntegerField(read_only=True)
    order_count = serializers.IntegerField(read_only=True)
    city = serializers.SerializerMethodField()
    address = serializers.SerializerMethodField()

    def get_city(self, obj):
        address = obj.address
        return address.city if address else ""

    def get_address(self, obj):
        """The default address as one line, the way every profile prints it."""
        address = obj.address
        if not address:
            return ""
        parts = [
            address.address_line1,
            address.address_line2,
            address.landmark,
            address.city,
            address.state,
            address.postal_code,
        ]
        return ", ".join(str(part) for part in parts if part)

    class Meta:
        model = User
        fields = (
            "id",
            "name",
            "phone",
            "email",
            "dob",
            "is_active",
            "device",
            "source",
            "last_active_at",
            "city",
            "address",
            "appointment_count",
            "order_count",
            "date_joined",
        )


def _doctor_profile_for_provider(user):
    if not is_provider(user):
        return None
    return DoctorProfile.objects.filter(provider__user=user).first()


def _appointment_notification_data(appointment):
    """What the apps need to draw a notification row without fetching again.

    The partner app's notification list filters by consultation mode and puts a
    join button on the row for a waiting patient — both need the mode and the
    slot on the record, because a list of twenty rows cannot afford twenty
    round-trips to find them.
    """
    return {
        "appointment_id": appointment.pk,
        "consultation_mode": appointment.consultation_mode,
        "patient_name": appointment.patient.name,
        "scheduled_at": appointment.scheduled_at.isoformat(),
    }


def _diagnostic_booking_notification_data(booking):
    return {"diagnostic_booking_id": booking.pk}


def _format_appointment_datetime(appointment):
    local = timezone.localtime(appointment.scheduled_at)
    return local.strftime("%d %b %Y, %I:%M %p")


def _notify_appointment_booked(appointment):
    doctor_name = appointment.doctor.provider.name
    when = _format_appointment_datetime(appointment)
    notify(
        appointment.patient,
        NotificationType.APPOINTMENT_BOOKED,
        "Appointment booked",
        f"Your appointment with Dr. {doctor_name} on {when} is pending confirmation.",
        data=_appointment_notification_data(appointment),
    )
    provider_user = appointment.doctor.provider.user
    if provider_user:
        notify(
            provider_user,
            NotificationType.APPOINTMENT_BOOKED,
            f"{appointment.patient.name} Requested for {_mode_label(appointment)}",
            f"for {when}",
            data=_appointment_notification_data(appointment),
        )


def _mode_label(appointment) -> str:
    """ "online consult" / "In-clinic visit", as the notification rows read."""
    if appointment.consultation_mode == ConsultationMode.ONLINE:
        return "online consult"
    if appointment.consultation_mode == ConsultationMode.HOME_VISIT:
        return "home visit"
    return "In-clinic visit"


def _provider_user_for(appointment):
    return appointment.doctor.provider.user


def notify_appointment_reminder(appointment):
    """ "Reminder: Starts in 30 minutes." — to both sides, once, from the sweep.

    The patient gets it too: they are the one who has to be somewhere, or open
    the app for a video call, and a reminder only the doctor sees does not keep
    the appointment. Both rows are written in the same pass, so the sweep's
    dedupe — any existing reminder notification for this appointment — still
    makes a second run a no-op.
    """
    data = _appointment_notification_data(appointment)
    when = _format_appointment_datetime(appointment)
    sent = notify(
        appointment.patient,
        NotificationType.APPOINTMENT_REMINDER,
        f"Appointment with Dr. {appointment.doctor.provider.name}",
        f"Reminder: Starts in 30 minutes ({when}).",
        data=data,
    )
    provider_user = _provider_user_for(appointment)
    if provider_user:
        sent = notify(
            provider_user,
            NotificationType.APPOINTMENT_REMINDER,
            f"Consultation with {appointment.patient.name}",
            "Reminder: Starts in 30 minutes.",
            data=data,
        )
    return sent


def _notify_call_started(appointment):
    """The doctor has opened the room — tell the patient to come in.

    Sent on every token the doctor mints, not only the first: a doctor who
    drops out and rejoins is calling the patient again, and the patient may
    have missed the first push.
    """
    notify(
        appointment.patient,
        NotificationType.CONSULTATION_CALL_STARTED,
        f"Dr. {appointment.doctor.provider.name} is calling",
        "Tap to join your video consultation",
        data=_appointment_notification_data(appointment),
    )


def _notify_appointment_rated(appointment):
    provider_user = _provider_user_for(appointment)
    if not provider_user:
        return
    data = _appointment_notification_data(appointment)
    data["rating"] = appointment.patient_rating
    notify(
        provider_user,
        NotificationType.APPOINTMENT_RATED,
        "You received a new rating",
        f"from {appointment.patient.name}",
        data=data,
    )


def _notify_appointment_status_change(appointment, new_status):
    doctor_name = appointment.doctor.provider.name
    when = _format_appointment_datetime(appointment)
    mapping = {
        AppointmentStatus.CONFIRMED: (
            NotificationType.APPOINTMENT_CONFIRMED,
            "Appointment confirmed",
            f"Your appointment with Dr. {doctor_name} on {when} has been confirmed.",
        ),
        AppointmentStatus.REJECTED: (
            NotificationType.APPOINTMENT_REJECTED,
            "Appointment declined",
            f"Your appointment request with Dr. {doctor_name} on {when} was declined.",
        ),
        AppointmentStatus.COMPLETED: (
            NotificationType.APPOINTMENT_COMPLETED,
            "Appointment completed",
            f"Your appointment with Dr. {doctor_name} on {when} is marked completed.",
        ),
        AppointmentStatus.CANCELLED: (
            NotificationType.APPOINTMENT_CANCELLED,
            "Appointment cancelled",
            f"Your appointment with Dr. {doctor_name} on {when} was cancelled.",
        ),
        # No notification type of its own: the row reads the same to the
        # patient either way, and a new type means a release of all three apps
        # before anything can render it.
        AppointmentStatus.NO_SHOW: (
            NotificationType.APPOINTMENT_CANCELLED,
            "Marked as no show",
            f"Your appointment with Dr. {doctor_name} on {when} was marked as a no show.",
        ),
    }
    entry = mapping.get(new_status)
    if not entry:
        return
    ntype, title, body = entry
    notify(
        appointment.patient,
        ntype,
        title,
        body,
        data=_appointment_notification_data(appointment),
    )
    # The doctor gets the completion too — it is the row their notification list
    # hangs "Add notes" off, and the note is only worth writing while the
    # consultation is fresh.
    if new_status == AppointmentStatus.COMPLETED:
        provider_user = _provider_user_for(appointment)
        if provider_user:
            notify(
                provider_user,
                NotificationType.APPOINTMENT_COMPLETED,
                f"Consultation with {appointment.patient.name} marked complete",
                "Upload notes if required.",
                data=_appointment_notification_data(appointment),
            )


def _notify_provider_appointment_cancelled(appointment):
    """The patient dropped the slot, and the provider is the one who replans.

    `_notify_appointment_status_change` is the doctor-initiated direction and
    notifies the patient; this is the other way round. Nothing told the doctor
    at all before, so a cancelled slot stayed blocked in their day.
    """
    provider_user = _provider_user_for(appointment)
    if not provider_user:
        return
    when = _format_appointment_datetime(appointment)
    reason = appointment.cancellation_reason
    notify(
        provider_user,
        NotificationType.APPOINTMENT_CANCELLED,
        f"{appointment.patient.name} cancelled their appointment",
        f"{when} is free again." + (f" Reason: {reason}" if reason else ""),
        data=_appointment_notification_data(appointment),
    )


def _booking_kind_for_provider(center) -> str:
    """Lab / imaging / home-care bookings follow the centre's provider type."""
    mapping = {
        ProviderType.LAB.value: DiagnosticBookingKind.LAB,
        ProviderType.DIAGNOSTIC_CENTER.value: DiagnosticBookingKind.DIAGNOSTIC,
        ProviderType.HOME_HEALTHCARE.value: DiagnosticBookingKind.HOME_HEALTHCARE,
    }
    return mapping.get(getattr(center, "provider_type", ""), DiagnosticBookingKind.LAB)


def _notify_diagnostic_booking_requested(booking):
    notify(
        booking.patient,
        NotificationType.DIAG_BOOKING_REQUESTED,
        "Booking received",
        "Your diagnostic test booking has been received and is pending confirmation.",
        data=_diagnostic_booking_notification_data(booking),
    )
    # The centre has to hear about it too, or a new booking only surfaces when
    # the lab happens to open its queue. Its notification list already renders
    # this type as "New booking" and opens the booking from it.
    center_user = booking.center.user if booking.center_id else None
    if center_user:
        notify(
            center_user,
            NotificationType.DIAG_BOOKING_REQUESTED,
            f"{booking.patient.name} booked a test",
            "Open the booking to confirm it.",
            data=_diagnostic_booking_notification_data(booking),
        )


def _notify_diagnostic_booking_status_change(booking, new_status):
    mapping = {
        DiagnosticBookingStatus.CONFIRMED: (
            NotificationType.DIAG_BOOKING_CONFIRMED,
            "Booking confirmed",
            "Your diagnostic test booking has been confirmed.",
        ),
        DiagnosticBookingStatus.SLOT_ALLOTTED: (
            NotificationType.DIAG_BOOKING_CONFIRMED,
            "Slot allotted",
            "A slot has been allotted for your diagnostic test.",
        ),
        DiagnosticBookingStatus.ASSIGNED: (
            NotificationType.DIAG_BOOKING_CONFIRMED,
            "Visit assigned",
            "A clinician has been assigned for your home healthcare visit.",
        ),
        DiagnosticBookingStatus.SAMPLE_COLLECTED: (
            NotificationType.DIAG_SAMPLE_COLLECTED,
            "Sample collected",
            "Your diagnostic test sample has been collected.",
        ),
        DiagnosticBookingStatus.PATIENT_ARRIVED: (
            NotificationType.DIAG_SAMPLE_COLLECTED,
            "Checked in",
            "You have been checked in for your diagnostic test.",
        ),
        DiagnosticBookingStatus.IN_PROGRESS: (
            NotificationType.DIAG_SAMPLE_COLLECTED,
            "Visit in progress",
            "Your home healthcare visit is in progress.",
        ),
        DiagnosticBookingStatus.TEST_DONE: (
            NotificationType.DIAG_SAMPLE_COLLECTED,
            "Test done",
            "Your diagnostic test has been completed. The report will follow.",
        ),
        DiagnosticBookingStatus.REPORT_GENERATED: (
            NotificationType.DIAG_BOOKING_COMPLETED,
            "Report ready",
            "Your diagnostic test report is ready.",
        ),
        DiagnosticBookingStatus.COMPLETED: (
            NotificationType.DIAG_BOOKING_COMPLETED,
            "Test completed",
            "Your diagnostic test results are ready.",
        ),
        DiagnosticBookingStatus.CANCELLED: (
            NotificationType.DIAG_BOOKING_CANCELLED,
            "Booking cancelled",
            "Your diagnostic test booking has been cancelled.",
        ),
    }
    entry = mapping.get(new_status)
    if not entry:
        return
    ntype, title, body = entry
    notify(
        booking.patient,
        ntype,
        title,
        body,
        data=_diagnostic_booking_notification_data(booking),
    )


class DoctorListAPIView(ListAPIView):
    serializer_class = DoctorListSerializer
    pagination_class = GenericPaginationClass
    permission_classes = [ReadOnlyOrAdmin]
    # `?search=` is handled in get_queryset, not by SearchFilter: patients type
    # "children doctor near me" or misspell a speciality, and a literal
    # substring match returned nothing. See healthcare/doctor_search.py.
    filter_backends = [
        DjangoFilterBackend,
        filters.OrderingFilter,
    ]
    search_fields = [
        "provider__name",
        "provider__specialty",
        "clinic_city",
        "biography",
    ]
    # `distance` needs `?lat=&lng=`; without them, or for a clinic with no
    # coordinates, it is NULL, which Postgres sorts last on ascending order.
    ordering_fields = [
        "rating_avg",
        "fee_online",
        "experience_years",
        "created_at",
        "distance",
    ]

    def get_queryset(self):
        qs = self._annotate_distance(
            DoctorProfile.objects.filter(
                is_verified=True,
                verification_status=VerificationStatus.APPROVED,
            )
            .select_related("provider")
            .prefetch_related("specialties"),
        )
        specialty = self.request.query_params.get("specialty")
        city = self.request.query_params.get("city")
        if specialty:
            qs = self._filter_by_specialty(qs, specialty)
        if city:
            qs = qs.filter(clinic_city__icontains=city)
        search = self.request.query_params.get("search", "").strip()
        if search:
            qs = qs.filter(self._search_q(search))
        return qs.distinct()

    def _annotate_distance(self, qs):
        """Same contract as the centres list: always annotate, null if unknown."""
        lat = _float_param(self.request, "lat")
        lng = _float_param(self.request, "lng")
        if lat is None or lng is None:
            return qs.annotate(distance=Value(None, output_field=FloatField()))
        return qs.annotate(
            distance=_distance_km(lat, lng, "clinic_latitude", "clinic_longitude"),
        )

    @classmethod
    def _search_q(cls, term: str) -> Q:
        stems, rest = parse_doctor_query(term)
        q = Q()
        if stems:
            spec = Q()
            for stem in stems:
                spec |= Q(provider__specialty__icontains=stem) | Q(
                    specialties__name__icontains=stem,
                )
            q &= spec
        # What is left (a name, a city) matches the way SearchFilter did:
        # every word must appear in at least one field.
        for word in rest.split():
            any_field = Q()
            for field in cls.search_fields:
                any_field |= Q(**{f"{field}__icontains": word})
            q &= any_field
        return q

    @staticmethod
    def _filter_by_specialty(qs, specialty: str):
        """Match the `specialties` rows, falling back to the provider's own text.

        Only a handful of doctors have ever had the `specialties` M2M filled
        in; the rest carry the same information as free text in
        `Provider.specialty`, which is what the onboarding form writes. Keying
        the filter purely on the M2M meant the speciality grid in the apps
        returned an empty list for nearly every speciality a patient tapped.

        A numeric value is still read as a MedicalSpecialty id — that is what
        the clients send — but the name behind that id is also matched against
        the text field so linked and unlinked doctors come back together. A
        non-numeric value is treated as the name directly.
        """
        name = specialty
        if specialty.isdigit():
            linked = Q(specialties__id=specialty)
            name = (
                MedicalSpecialty.objects.filter(pk=specialty)
                .values_list("name", flat=True)
                .first()
            )
            if not name:
                return qs.filter(linked)
        else:
            linked = Q(specialties__name__iexact=specialty)
        return qs.filter(linked | Q(provider__specialty__iexact=name))


class DoctorDetailAPIView(APIView):
    permission_classes = [ReadOnlyOrAdmin]

    def get(self, request, provider_id: int):
        qs = DoctorProfile.objects.select_related("provider").prefetch_related(
            "specialties",
            "availability_slots",
        )
        if not (request.user.is_authenticated and request.user.is_staff):
            qs = qs.filter(is_verified=True)
        doctor = get_object_or_404(qs, provider_id=provider_id)
        data = DoctorDetailSerializer(doctor).data
        data["availability"] = DoctorAvailabilitySerializer(
            doctor.availability_slots.filter(is_active=True),
            many=True,
        ).data
        # `availability` is weekly opening hours; the booking screen cuts them
        # into slots. Without the taken ones it offered slots another patient
        # already had, and the booking came back 400 at the end of the flow.
        data["booked_slots"] = booked_slots(doctor)
        data["is_saved"] = False
        if request.user.is_authenticated:
            data["is_saved"] = SavedDoctor.objects.filter(
                user=request.user,
                doctor=doctor,
            ).exists()
        return Response(data)


class SavedDoctorAPIView(APIView):
    permission_classes = [IsCustomer]

    def get(self, request):
        saved = SavedDoctor.objects.filter(user=request.user).select_related(
            "doctor__provider",
        )
        return Response(DoctorListSerializer([s.doctor for s in saved], many=True).data)

    def post(self, request):
        doctor_id = request.data.get("doctor_id")
        if not doctor_id:
            return Response(
                {"detail": "doctor_id is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        doctor = get_object_or_404(DoctorProfile, pk=doctor_id)
        SavedDoctor.objects.get_or_create(user=request.user, doctor=doctor)
        return Response({"detail": "Doctor saved"}, status=status.HTTP_201_CREATED)

    def delete(self, request):
        doctor_id = request.data.get("doctor_id") or request.query_params.get(
            "doctor_id",
        )
        if not doctor_id:
            return Response(
                {"detail": "doctor_id is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        deleted, _ = SavedDoctor.objects.filter(
            user=request.user,
            doctor_id=doctor_id,
        ).delete()
        if not deleted:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response(status=status.HTTP_204_NO_CONTENT)


class QualificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Qualification
        fields = ("id", "name", "level", "is_active")


class QualificationViewSet(viewsets.ModelViewSet):
    """Option source for the doctor form's qualifications picker."""

    queryset = Qualification.objects.all()
    serializer_class = QualificationSerializer
    permission_classes = [ReadOnlyOrAdmin]
    pagination_class = GenericPaginationClass
    filterset_fields = ["is_active", "level"]


class MedicalSpecialtyViewSet(viewsets.ModelViewSet):
    queryset = MedicalSpecialty.objects.all()
    serializer_class = MedicalSpecialtySerializer
    permission_classes = [ReadOnlyOrAdmin]
    pagination_class = GenericPaginationClass
    filterset_fields = ["is_active", "name"]
    search_fields = ["name"]
    ordering_fields = ["name", "created_at"]

    def get_queryset(self):
        return _visible_to(super().get_queryset(), self.request)


class AppointmentViewSet(viewsets.ModelViewSet):
    pagination_class = GenericPaginationClass
    # No PUT: every client patches. DELETE stays only for the dashboard's
    # "Delete consultation" action, and `destroy` below locks it to staff —
    # deleting an appointment cascades away the consultation thread and the
    # prescription, which a patient must not be able to do to their own
    # medical record.
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    # `patient` lets the admin dashboard show one patient's consultation
    # history without a bespoke endpoint; `doctor` does the same for the
    # doctor profile page, which reports that doctor's own consultation
    # counts and reviews.
    filterset_fields = ["status", "consultation_mode", "patient", "doctor"]
    ordering_fields = [
        "id",
        "scheduled_at",
        "created_at",
        "status",
        "consultation_mode",
        "patient__name",
        "doctor__provider__name",
        "doctor__clinic_city",
    ]
    # SearchFilter is a default backend, but without search_fields it is a
    # no-op: `?search=` was silently ignored and returned the whole list.
    search_fields = [
        "patient__name",
        "patient__phone",
        "doctor__provider__name",
        "doctor__clinic_city",
    ]

    def perform_create(self, serializer):
        appointment = serializer.save()
        _notify_appointment_booked(appointment)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        return Response(
            AppointmentSerializer(serializer.instance).data,
            status=status.HTTP_201_CREATED,
        )

    def get_permissions(self):
        # Staff get the whole surface, not just reads. Support agents have to
        # reschedule, annotate and cancel on a patient's behalf — and until
        # this covered every action, the dashboard's "Cancel appointment"
        # button called an endpoint that answered 403 for the only role that
        # could see the button.
        if self.request.user.is_staff:
            return [IsAdmin()]
        return [IsCustomer()]

    def destroy(self, request, *args, **kwargs):
        if not request.user.is_staff:
            raise MethodNotAllowed(request.method)
        return super().destroy(request, *args, **kwargs)

    def get_queryset(self):
        qs = Appointment.objects.select_related(
            "patient",
            "doctor__provider__user",
        )
        # The queue's tab strip is a group of statuses, not one status. See
        # `masters/buckets.py` for why this cannot be a `filterset_field`.
        qs = apply_bucket(
            qs,
            self.request.query_params.get("bucket"),
            APPOINTMENT_BUCKETS,
        )
        if self.request.user.is_staff:
            return qs
        return qs.filter(patient=self.request.user)

    def get_serializer_class(self):
        if self.action == "create":
            return AppointmentCreateSerializer
        # Support agents move appointments between states on the phone; the
        # patient-facing serializer locks `status` so a customer cannot mark
        # their own consultation completed.
        if self.request.user.is_staff:
            return AdminAppointmentSerializer
        return AppointmentSerializer

    @action(detail=True, methods=["post"])
    def checkout(self, request, pk=None):
        appointment = self.get_object()
        if appointment.consultation_mode != ConsultationMode.ONLINE:
            return Response(
                {"detail": "Checkout only for online consultations."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if appointment.payment_status == AppointmentPaymentStatus.PAID:
            return Response(
                {"detail": "Already paid."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        # A zero-fee consultation has no order to open — the gateway rejects
        # anything under ₹1. Settle it here and answer with a null order, which
        # is the shape the app already reads as "nothing left to pay".
        if is_free_appointment(appointment):
            settle_free_appointment(appointment)
            return Response(
                {
                    "appointment": AppointmentSerializer(
                        appointment,
                        context={"request": request},
                    ).data,
                    "razorpay_order": None,
                },
            )
        try:
            razorpay_order = create_appointment_checkout(appointment)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(
            {
                "appointment": AppointmentSerializer(appointment).data,
                "razorpay_order": {
                    "id": razorpay_order.get("id"),
                    "amount": razorpay_order.get("amount"),
                    "currency": razorpay_order.get("currency"),
                },
            },
        )

    @action(detail=True, methods=["post"], url_path="confirm-payment")
    def confirm_payment(self, request, pk=None):
        appointment = self.get_object()
        order_id = request.data.get("razorpay_order_id")
        payment_id = request.data.get("razorpay_payment_id")
        signature = request.data.get("razorpay_signature")
        if not order_id or not payment_id:
            return Response(
                {"detail": "Missing payment fields."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            confirm_appointment_payment(
                appointment,
                order_id,
                payment_id,
                signature,
                request.data,
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        appointment.refresh_from_db()
        return Response(
            AppointmentSerializer(appointment, context={"request": request}).data,
        )

    @action(detail=True, methods=["post"], url_path="video-token")
    def video_token(self, request, pk=None):
        appointment = self.get_object()
        if not patient_can_join_video(appointment):
            return Response(
                {"detail": "Video call not available yet."},
                status=status.HTTP_403_FORBIDDEN,
            )
        client = __import__(
            "docatho_backend.healthcare.hms",
            fromlist=["HMSClient"],
        ).HMSClient()
        payload = mint_video_token(
            appointment,
            user=request.user,
            role=client.patient_role,
        )
        return Response(payload)

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        appointment = self.get_object()
        if appointment.status in (
            AppointmentStatus.COMPLETED,
            AppointmentStatus.CANCELLED,
            AppointmentStatus.NO_SHOW,
            # A consultation that has started is left, not cancelled: the
            # doctor is in the room and the fee has been earned.
            AppointmentStatus.IN_PROGRESS,
        ):
            return Response(
                {"detail": "Cannot cancel."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        appointment.status = AppointmentStatus.CANCELLED
        appointment.cancellation_reason = str(request.data.get("reason") or "")[:255]
        appointment.save(
            update_fields=["status", "cancellation_reason", "updated_at"]
        )
        _notify_provider_appointment_cancelled(appointment)
        return Response(AppointmentSerializer(appointment).data)

    @action(detail=True, methods=["post"])
    def rate(self, request, pk=None):
        appointment = self.get_object()
        if appointment.status != AppointmentStatus.COMPLETED:
            return Response(
                {"detail": "Only completed appointments can be rated."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        rating = request.data.get("rating")
        if not rating or not (1 <= int(rating) <= 5):
            return Response(
                {"detail": "rating must be 1-5."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        appointment.patient_rating = int(rating)
        appointment.patient_feedback = request.data.get("feedback", "")
        appointment.save(
            update_fields=["patient_rating", "patient_feedback", "updated_at"],
        )
        from django.db.models import Avg

        stats = Appointment.objects.filter(
            doctor=appointment.doctor,
            patient_rating__isnull=False,
        ).aggregate(avg=Avg("patient_rating"), cnt=Count("id"))
        appointment.doctor.rating_avg = stats["avg"] or 0
        appointment.doctor.review_count = stats["cnt"]
        appointment.doctor.save(
            update_fields=["rating_avg", "review_count", "updated_at"],
        )
        _notify_appointment_rated(appointment)
        return Response(AppointmentSerializer(appointment).data)


def _visible_to(queryset, request):
    """Hide deactivated rows from patients; show them all to staff.

    These querysets were hardcoded to ``is_active=True``, so an admin who
    unchecked "Bookable by patients" watched the row vanish from the dashboard
    with no filter and no URL that could bring it back — and every subsequent
    PATCH 404'd, because the object was outside the viewset's own queryset.
    Recovery meant Django admin or SQL. ``MedicineViewset`` never had the bug,
    which is why the Medicines page's Active/Inactive filter works.
    """
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated and user.is_staff:
        return queryset
    return queryset.filter(is_active=True)


class DiagnosticTestCategoryViewSet(viewsets.ModelViewSet):
    queryset = DiagnosticTestCategory.objects.all()
    serializer_class = DiagnosticTestCategorySerializer
    permission_classes = [ReadOnlyOrAdmin]
    pagination_class = GenericPaginationClass
    filterset_fields = ["is_active", "name"]
    search_fields = ["name"]
    ordering_fields = ["name", "created_at"]

    def get_queryset(self):
        return _visible_to(super().get_queryset(), self.request)


class DiagnosticTestViewSet(viewsets.ModelViewSet):
    queryset = DiagnosticTest.objects.all().select_related("category", "provider")
    serializer_class = DiagnosticTestSerializer
    permission_classes = [ReadOnlyOrAdmin]
    pagination_class = GenericPaginationClass
    filterset_fields = [
        "category",
        "is_active",
        "provider",
        "test_kind",
        "home_sample_available",
    ]
    search_fields = ["name", "description"]
    ordering_fields = ["name", "price", "mrp", "created_at"]

    def get_queryset(self):
        return _visible_to(super().get_queryset(), self.request)


# Types a patient browsing "Diagnostics" expects to find. `Lab` and
# `Diagnostic Center` are the same business to them — which one a partner was
# filed under is an admin's choice on the onboarding form, so keying the list
# on one of the two hides real centres.
DIAGNOSTIC_PROVIDER_TYPES = (
    ProviderType.DIAGNOSTIC_CENTER.value,
    ProviderType.LAB.value,
)

# Percent off list price, per test, in SQL — the aggregate form of
# `DiagnosticTest.discount_percent`. Only ever used under a filter that
# excludes mrp <= 0, which would divide by zero.
_TEST_DISCOUNT = ExpressionWrapper(
    (F("diagnostic_tests__mrp") - F("diagnostic_tests__price"))
    * 100
    / F("diagnostic_tests__mrp"),
    output_field=FloatField(),
)


def _float_param(request, name):
    """Read one numeric query param, or raise 400 rather than 500."""
    raw = request.query_params.get(name)
    if raw in (None, ""):
        return None
    try:
        return float(raw)
    except ValueError:
        raise serializers.ValidationError({name: "Must be a number."}) from None


def _distance_km(lat, lng, lat_field="latitude", lng_field="longitude"):
    """Straight-line km from (lat, lng), as an equirectangular approximation.

    Good to a few metres over a city, needs no PostGIS, and keeps distance in
    SQL so it can be ordered and paginated. Longitude is scaled by cos(lat)
    because a degree of longitude narrows towards the poles; skipping that
    makes everything east-west of the patient look ~12% further away in
    Hyderabad.
    """
    lng_scale = math.cos(math.radians(lat))
    return ExpressionWrapper(
        111.32
        * Sqrt(
            Power(Cast(lat_field, FloatField()) - lat, 2)
            + Power((Cast(lng_field, FloatField()) - lng) * lng_scale, 2),
        ),
        output_field=FloatField(),
    )


class DiagnosticCentreSerializer(serializers.ModelSerializer):
    """A diagnostic centre as the patient app lists it.

    `Provider` is one table for doctors, chemists and labs, and most of it is
    none of a patient's business — bank details, commission, the POC's phone.
    This is the narrow public face of a lab row, which is why it is here and
    not an extension of `AdminProviderSerializer`.
    """

    test_count = serializers.IntegerField(read_only=True, default=0)
    max_discount_percent = serializers.SerializerMethodField()
    distance_km = serializers.SerializerMethodField()
    is_verified = serializers.SerializerMethodField()

    class Meta:
        model = Provider
        fields = (
            "id",
            "name",
            "specialty",
            "description",
            "logo_url",
            "city",
            "location",
            "address_line1",
            "address_line2",
            "pincode",
            "map_url",
            "latitude",
            "longitude",
            "distance_km",
            "rating_avg",
            "review_count",
            "is_online",
            "test_count",
            "max_discount_percent",
            "is_verified",
        )

    def get_max_discount_percent(self, obj) -> int | None:
        """The deepest discount any of this centre's tests actually carries.

        None rather than 0 when nothing is discounted: the offer badge should
        disappear, not read "Upto 0% off". Two of the three live centres have
        no MRP spread at all.
        """
        value = getattr(obj, "max_discount", None)
        return int(value) if value else None

    def get_distance_km(self, obj) -> float | None:
        value = getattr(obj, "distance", None)
        return round(value, 1) if value is not None else None

    def get_is_verified(self, obj) -> bool:
        return obj.onboarding_status == OnboardingStatus.APPROVED


class DiagnosticCentreViewSet(viewsets.ReadOnlyModelViewSet):
    """Public list + detail of the diagnostic centres a patient can book at.

    Read-only on purpose: a centre is edited through the admin portal's
    provider endpoints, which already own validation for phones, commission
    and onboarding status. The tests a centre runs are not embedded — they are
    paginated and filtered in their own right at
    `/api/healthcare/diagnostic-tests/?provider=<id>`.

    `?lat=&lng=` turns on `distance_km` and the `distance` ordering;
    `?within_km=` and `?min_rating=` are the list's filter chips.
    """

    serializer_class = DiagnosticCentreSerializer
    permission_classes = [ReadOnlyOrAdmin]
    pagination_class = GenericPaginationClass
    filterset_fields = ["city"]
    search_fields = ["name", "location", "city", "specialty"]
    ordering_fields = [
        "name",
        "rating_avg",
        "review_count",
        "test_count",
        "max_discount",
        "distance",
    ]
    ordering = ["-rating_avg", "name"]

    def get_queryset(self):
        qs = Provider.objects.filter(
            provider_type__in=DIAGNOSTIC_PROVIDER_TYPES,
            onboarding_status=OnboardingStatus.APPROVED,
        ).annotate(
            test_count=Count(
                "diagnostic_tests",
                filter=Q(diagnostic_tests__is_active=True),
                distinct=True,
            ),
            max_discount=Max(
                _TEST_DISCOUNT,
                filter=Q(
                    diagnostic_tests__is_active=True,
                    diagnostic_tests__mrp__gt=0,
                ),
            ),
        )
        # A centre with no active tests is a dead end: the card lists it, the
        # patient taps it, and the detail screen has nothing to book. Four of
        # the eight approved diagnostic partners are in that state, so this is
        # the list's own correctness, not a defensive filter.
        #
        # List only. On detail it would 404 the centre of an existing booking
        # the moment its last test went inactive, which is a broken bookings
        # screen rather than a tidy list.
        if self.action == "list":
            qs = qs.filter(test_count__gt=0)
        qs = self._annotate_distance(qs)
        min_rating = _float_param(self.request, "min_rating")
        if min_rating is not None:
            qs = qs.filter(rating_avg__gte=min_rating)
        within_km = _float_param(self.request, "within_km")
        if within_km is not None:
            # A centre with no coordinates is unknown-distance, not nearby:
            # `distance__lte` already drops its NULL, which is what we want.
            qs = qs.filter(distance__lte=within_km)
        return qs

    def _annotate_distance(self, qs):
        """Always annotate `distance`, null when there is nothing to measure.

        Annotating it conditionally would make `?ordering=distance` a 500 for
        every client that forgot to send coordinates.
        """
        lat = _float_param(self.request, "lat")
        lng = _float_param(self.request, "lng")
        if lat is None or lng is None:
            return qs.annotate(distance=Value(None, output_field=FloatField()))
        return qs.annotate(distance=_distance_km(lat, lng))


class DiagnosticPackageViewSet(viewsets.ModelViewSet):
    queryset = (
        DiagnosticPackage.objects.all()
        .select_related("provider")
        .prefetch_related("tests")
    )
    serializer_class = DiagnosticPackageSerializer
    permission_classes = [ReadOnlyOrAdmin]
    pagination_class = GenericPaginationClass
    filterset_fields = ["is_active", "provider"]
    search_fields = ["name", "description", "tests__name"]
    ordering_fields = ["name", "price", "created_at"]

    def get_queryset(self):
        return _visible_to(super().get_queryset(), self.request)


class DiagnosticBookingViewSet(viewsets.ModelViewSet):
    permission_classes = [IsCustomer]
    serializer_class = DiagnosticBookingSerializer
    pagination_class = GenericPaginationClass
    # A patient cancels by PATCHing the status; nothing calls DELETE or PUT
    # here, and a booking carries its results, so it is not a client's to
    # destroy. The dashboard deletes through `AdminDiagnosticBookingViewSet`.
    http_method_names = ["get", "post", "patch", "head", "options"]
    filterset_fields = ["status", "kind"]
    ordering_fields = ["created_at", "scheduled_date"]

    def perform_create(self, serializer):
        booking = serializer.save()
        _notify_diagnostic_booking_requested(booking)

    def get_queryset(self):
        return DiagnosticBooking.objects.filter(
            patient=self.request.user,
        ).prefetch_related("tests", "packages")


class MedicineReminderViewSet(viewsets.ModelViewSet):
    serializer_class = MedicineReminderSerializer
    permission_classes = [IsCustomer]
    pagination_class = GenericPaginationClass
    filterset_fields = ["is_active"]

    def get_queryset(self):
        return MedicineReminder.objects.filter(user=self.request.user)


class WishlistViewSet(viewsets.ModelViewSet):
    serializer_class = WishlistSerializer
    permission_classes = [IsCustomer]
    pagination_class = GenericPaginationClass

    def get_queryset(self):
        return (
            WishlistItem.objects.filter(user=self.request.user)
            .select_related("medicine")
            .order_by("-created_at")
        )


class AdminSupportTicketSerializer(SupportTicketSerializer):
    """
    Triage fields the reporter is not allowed to set.

    Priority and assignment are decisions the support desk makes; leaving them
    read-only for everyone meant the dashboard's Priority select wrote nothing
    and silently reverted on the next fetch.
    """

    class Meta(SupportTicketSerializer.Meta):
        read_only_fields = (
            "id",
            "reporter_name",
            "reporter_phone",
            "created_at",
            "updated_at",
        )


class SupportTicketViewSet(viewsets.ModelViewSet):
    serializer_class = SupportTicketSerializer
    pagination_class = GenericPaginationClass
    filterset_fields = ["status", "priority", "about_provider"]
    # Admins triage by subject or by who raised the ticket; customers only
    # ever search their own queryset, so the reporter fields are safe here.
    search_fields = ["subject", "description", "user__name", "user__phone"]
    ordering_fields = ["created_at", "status", "priority", "id"]

    def get_serializer_class(self):
        if self.request.user.is_authenticated and self.request.user.is_staff:
            return AdminSupportTicketSerializer
        return SupportTicketSerializer

    def get_permissions(self):
        # Staff raise tickets too — the dashboard's "Raise a ticket" button.
        # Without this, `create` fell through to IsCustomer and an admin got a
        # 403 from the one screen that offers the action.
        if self.request.user.is_staff:
            return [IsAdmin()]
        if self.action in ("create", "list", "retrieve"):
            return [IsCustomer()]
        return [IsAdmin()]

    def get_queryset(self):
        queryset = (
            SupportTicket.objects.select_related("user", "about_provider").all()
            if self.request.user.is_staff
            else SupportTicket.objects.filter(user=self.request.user)
        )
        # "In Progress" is open *and* in progress; see `masters/buckets.py`.
        return apply_bucket(
            queryset,
            self.request.query_params.get("bucket"),
            TICKET_BUCKETS,
        )


class ContentPageViewSet(viewsets.ModelViewSet):
    serializer_class = ContentPageSerializer
    permission_classes = [ReadOnlyOrAdmin]
    pagination_class = GenericPaginationClass
    filterset_fields = ["page_type", "is_published"]
    search_fields = ["title", "body"]
    ordering_fields = ["title", "sort_order", "updated_at"]

    def get_queryset(self):
        qs = ContentPage.objects.all()
        if not self.request.user.is_staff:
            qs = qs.filter(is_published=True)
        return qs


class AIChatBurstThrottle(UserRateThrottle):
    scope = "ai_chat_burst"


class AIChatDailyThrottle(UserRateThrottle):
    scope = "ai_chat_day"


class AIChatAPIView(APIView):
    permission_classes = [IsCustomer]
    # Every message costs money at the model and the endpoint is the one place
    # a scripted client could both run up a bill and spam a patient's history.
    throttle_classes = [AIChatBurstThrottle, AIChatDailyThrottle]

    # A voice note or a document arrives as multipart; a plain text turn is
    # still JSON, so both parsers stay on.
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def post(self, request):
        message = (request.data.get("message") or "").strip()[:MAX_MESSAGE_CHARS]
        session_id = request.data.get("session_id")
        history = request.data.get("history", [])
        if isinstance(history, str):
            # Multipart cannot carry a list, so the client sends JSON text.
            try:
                history = json.loads(history)
            except ValueError:
                history = []
        upload = request.FILES.get("attachment")

        if not message and not upload:
            return Response(
                {"detail": "message or attachment is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        attachment_payload = None
        if upload:
            mime = (upload.content_type or "").split(";")[0].strip().lower()
            if mime not in ALLOWED_ATTACHMENT_MIME:
                return Response(
                    {"detail": "Only voice notes, PDFs and images can be attached."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if upload.size > MAX_ATTACHMENT_BYTES:
                return Response(
                    {"detail": "Attachments are limited to 10 MB."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            # Read once for the model; the same file object is saved below, so
            # rewind rather than reading it twice off the stream.
            data = upload.read()
            upload.seek(0)
            attachment_payload = {"mime": mime, "data": data}

        if session_id:
            session = get_object_or_404(AIChatSession, pk=session_id, user=request.user)
        else:
            if message:
                title = message[:50]
            elif upload:
                title = (
                    "Voice note" if mime in ALLOWED_AUDIO_MIME else "Shared a document"
                )
            else:
                title = "Health chat"
            session = AIChatSession.objects.create(user=request.user, title=title)

        user_message = AIChatMessage(session=session, role="user", content=message)
        if upload:
            user_message.attachment = upload
            user_message.attachment_kind = (
                "audio" if mime in ALLOWED_AUDIO_MIME else "file"
            )
            user_message.attachment_name = upload.name[:255]
            duration = request.data.get("duration_ms")
            if duration:
                with contextlib.suppress(TypeError, ValueError):
                    user_message.metadata = {"duration_ms": int(duration)}
        user_message.save()

        ai = HealthcareAIService()
        result = ai.chat(message, history, attachment=attachment_payload)
        AIChatMessage.objects.create(
            session=session,
            role="assistant",
            content=result.content,
            metadata={"source": result.source, **result.metadata},
        )
        return Response(
            {
                "session_id": session.id,
                "reply": result.content,
                "source": result.source,
                "metadata": result.metadata,
                "attachment_url": (
                    stored_file_url(user_message.attachment, request)
                    if user_message.attachment
                    else None
                ),
            },
        )


class AIChatSessionListAPIView(APIView):
    """The "All chats" list: one row per past session, newest first.

    The preview is the last assistant turn rather than the last turn outright —
    the title already carries what the user opened with, so echoing their own
    words under it reads as a repeat.
    """

    permission_classes = [IsCustomer]

    def get(self, request):
        sessions = (
            AIChatSession.objects.filter(user=request.user)
            .prefetch_related("messages")
            .order_by("-created_at")
        )
        data = []
        for session in sessions:
            messages = list(session.messages.all())
            last_reply = next(
                (m for m in reversed(messages) if m.role == "assistant"),
                None,
            )
            data.append(
                {
                    "id": session.id,
                    "title": session.title or "Health chat",
                    "preview": last_reply.content if last_reply else "",
                    "updated_at": (
                        messages[-1].created_at if messages else session.created_at
                    ),
                },
            )
        return Response(data)


class AIChatSessionDetailAPIView(APIView):
    """Every turn of one session, so a tapped chat reopens where it left off."""

    permission_classes = [IsCustomer]

    def get(self, request, session_id):
        session = get_object_or_404(AIChatSession, pk=session_id, user=request.user)
        return Response(
            {
                "id": session.id,
                "title": session.title or "Health chat",
                "messages": [
                    {
                        "role": m.role,
                        "content": m.content,
                        "created_at": m.created_at,
                        "attachment_url": (
                            stored_file_url(m.attachment, request)
                            if m.attachment
                            else None
                        ),
                        "attachment_kind": m.attachment_kind,
                        "attachment_name": m.attachment_name,
                        "duration_ms": (m.metadata or {}).get("duration_ms"),
                    }
                    for m in session.messages.all()
                ],
            },
        )


class AIPrescriptionAnalysisAPIView(APIView):
    permission_classes = [IsCustomer]

    def post(self, request):
        ai = HealthcareAIService()
        result = ai.analyze_prescription(
            request.data.get("text", ""),
            request.data.get("image_hint", ""),
        )
        return Response(
            {
                "analysis": result.content,
                "source": result.source,
                "metadata": result.metadata,
            },
        )


class ProviderDoctorProfileAPIView(APIView):
    permission_classes = [IsProvider]

    def get(self, request):
        profile = _doctor_profile_for_provider(request.user)
        if not profile:
            return Response(
                {"detail": "No doctor profile."},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(ProviderDoctorProfileSerializer(profile).data)

    def patch(self, request):
        profile = _doctor_profile_for_provider(request.user)
        if not profile:
            return Response(
                {"detail": "No doctor profile."},
                status=status.HTTP_404_NOT_FOUND,
            )
        serializer = ProviderDoctorProfileSerializer(
            profile,
            data=request.data,
            partial=True,
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


class ProviderAvailabilityAPIView(APIView):
    permission_classes = [IsProvider]

    def get(self, request):
        profile = _doctor_profile_for_provider(request.user)
        if not profile:
            return Response(status=status.HTTP_404_NOT_FOUND)
        slots = profile.availability_slots.filter(is_active=True)
        return Response(
            {
                "availability": DoctorAvailabilitySerializer(slots, many=True).data,
                "blocked_dates": [
                    {"date": b.date, "reason": b.reason}
                    for b in profile.blocked_dates.all()
                ],
            },
        )

    @staticmethod
    def _overlaps(profile, data, exclude_pk=None):
        """Whether these hours run into another active slot for the same mode.

        Two slots that overlap are not a harmless duplicate: the booking window
        check reads whichever matches first, and the doctor sees one set of
        hours in the app while patients can book against another.
        """
        qs = profile.availability_slots.filter(
            is_active=True,
            day_of_week=data["day_of_week"],
            consultation_mode=data["consultation_mode"],
            start_time__lt=data["end_time"],
            end_time__gt=data["start_time"],
        )
        if exclude_pk is not None:
            qs = qs.exclude(pk=exclude_pk)
        return qs.exists()

    def post(self, request):
        profile = _doctor_profile_for_provider(request.user)
        if not profile:
            return Response(status=status.HTTP_404_NOT_FOUND)
        serializer = DoctorAvailabilitySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if self._overlaps(profile, serializer.validated_data):
            return Response(
                {"detail": "Those hours overlap a slot you already have."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        slot = serializer.save(doctor=profile)
        return Response(
            DoctorAvailabilitySerializer(slot).data,
            status=status.HTTP_201_CREATED,
        )

    def patch(self, request):
        profile = _doctor_profile_for_provider(request.user)
        if not profile:
            return Response(status=status.HTTP_404_NOT_FOUND)
        slot = get_object_or_404(profile.availability_slots, pk=request.data.get("id"))
        serializer = DoctorAvailabilitySerializer(slot, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        merged = {
            "day_of_week": serializer.validated_data.get(
                "day_of_week", slot.day_of_week,
            ),
            "consultation_mode": serializer.validated_data.get(
                "consultation_mode", slot.consultation_mode,
            ),
            "start_time": serializer.validated_data.get("start_time", slot.start_time),
            "end_time": serializer.validated_data.get("end_time", slot.end_time),
        }
        # A soft delete (is_active=False) can never clash, and checking it would
        # stop a doctor removing one of two slots that already overlap.
        still_active = serializer.validated_data.get("is_active", slot.is_active)
        if still_active and self._overlaps(profile, merged, exclude_pk=slot.pk):
            return Response(
                {"detail": "Those hours overlap a slot you already have."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        serializer.save()
        return Response(serializer.data)


class ProviderBlockedDatesAPIView(APIView):
    """Days the doctor is not taking patients — leave, conferences, holidays.

    `GET /availability/` already returned these; there was no way to create or
    remove one, so a doctor could not take a day off at all.
    """

    permission_classes = [IsProvider]

    def post(self, request):
        profile = _doctor_profile_for_provider(request.user)
        if not profile:
            return Response(status=status.HTTP_404_NOT_FOUND)
        date = request.data.get("date")
        if not date:
            return Response(
                {"detail": "date is required (YYYY-MM-DD)."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        blocked, _ = BlockedDate.objects.get_or_create(
            doctor=profile,
            date=date,
            defaults={"reason": request.data.get("reason", "")},
        )
        return Response(
            {"date": blocked.date, "reason": blocked.reason},
            status=status.HTTP_201_CREATED,
        )

    def delete(self, request):
        profile = _doctor_profile_for_provider(request.user)
        if not profile:
            return Response(status=status.HTTP_404_NOT_FOUND)
        date = request.data.get("date") or request.query_params.get("date")
        if not date:
            return Response(
                {"detail": "date is required (YYYY-MM-DD)."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        deleted, _ = BlockedDate.objects.filter(doctor=profile, date=date).delete()
        if not deleted:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ProviderAppointmentListAPIView(APIView):
    permission_classes = [IsProvider]

    def get(self, request):
        profile = _doctor_profile_for_provider(request.user)
        if not profile:
            return Response(status=status.HTTP_404_NOT_FOUND)
        # Settle anything whose answer deadline has passed before answering, so
        # the queue never shows a request the platform has already accepted.
        auto_accept_overdue()
        qs = Appointment.objects.filter(doctor=profile).select_related(
            "patient",
            "doctor__provider",
        )
        status_filter = request.query_params.get("status")
        if status_filter:
            qs = qs.filter(status=status_filter)
        return Response(
            AppointmentSerializer(qs, many=True, context={"request": request}).data,
        )

    def patch(self, request):
        profile = _doctor_profile_for_provider(request.user)
        if not profile:
            return Response(status=status.HTTP_404_NOT_FOUND)
        appointment = get_object_or_404(
            Appointment,
            pk=request.data.get("appointment_id"),
            doctor=profile,
        )
        new_status = request.data.get("status")
        allowed = {
            AppointmentStatus.CONFIRMED,
            AppointmentStatus.REJECTED,
            AppointmentStatus.IN_PROGRESS,
            AppointmentStatus.COMPLETED,
            AppointmentStatus.CANCELLED,
            # The patient did not turn up. Without this the doctor's only way
            # to clear the row was "Completed", which paid them for it.
            AppointmentStatus.NO_SHOW,
        }
        if new_status not in allowed:
            return Response(
                {"detail": "Invalid status"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        appointment.status = new_status
        if "prescription_notes" in request.data:
            appointment.prescription_notes = request.data["prescription_notes"]
        update_fields = ["status", "updated_at"]
        if "prescription_notes" in request.data:
            update_fields.append("prescription_notes")
        # A no-show carries a reason too ("Patient did not show up"), and it is
        # the only record of why the slot was burnt, so it must not be dropped
        # just because the status is not `cancelled`.
        if new_status in (AppointmentStatus.CANCELLED, AppointmentStatus.NO_SHOW):
            appointment.cancellation_reason = str(
                request.data.get("cancellation_reason", ""),
            )[:255]
            update_fields.append("cancellation_reason")
        if new_status == AppointmentStatus.COMPLETED:
            appointment.completed_at = timezone.now()
            update_fields.append("completed_at")
        appointment.save(update_fields=update_fields)
        _notify_appointment_status_change(appointment, new_status)
        return Response(AppointmentSerializer(appointment).data)


class ProviderAppointmentDetailAPIView(APIView):
    """One appointment, with the patient history the detail screen shows.

    The app used to carry every field across as navigation params, which meant
    the detail screen showed whatever the list happened to have fetched and
    could not show anything the list did not — the payment split and the
    patient's previous consultations among them.
    """

    permission_classes = [IsProvider]

    def get(self, request, appointment_id: int):
        profile = _doctor_profile_for_provider(request.user)
        if not profile:
            return Response(status=status.HTTP_404_NOT_FOUND)
        appointment = get_object_or_404(
            Appointment.objects.select_related("patient", "doctor__provider"),
            pk=appointment_id,
            doctor=profile,
        )
        return Response(
            AppointmentSerializer(
                appointment,
                context={"request": request, "with_history": True},
            ).data,
        )


def _center_for_provider(user):
    """The lab / diagnostic centre the signed-in partner runs, if any.

    Bookings are attached to a `Provider`, not to a `DoctorProfile`, so this is
    deliberately not `_doctor_profile_for_provider`: a centre has no doctor
    profile and would have matched nothing.
    """
    if not is_provider(user):
        return None
    return Provider.objects.filter(user=user).first()


#: What a centre is allowed to move a booking to. Deliberately narrower than
#: `DiagnosticBookingStatus`: only an admin cancels on a patient's behalf, and
#: `requested` is where a booking starts — nothing may move back into it.
CENTER_ALLOWED_BOOKING_STATUSES = frozenset(
    {
        DiagnosticBookingStatus.CONFIRMED,
        DiagnosticBookingStatus.SLOT_ALLOTTED,
        DiagnosticBookingStatus.PATIENT_ARRIVED,
        DiagnosticBookingStatus.SAMPLE_COLLECTED,
        DiagnosticBookingStatus.TEST_DONE,
        DiagnosticBookingStatus.IN_PROGRESS,
        DiagnosticBookingStatus.REPORT_GENERATED,
        DiagnosticBookingStatus.COMPLETED,
        DiagnosticBookingStatus.CANCELLED,
    },
)


class ProviderDiagnosticBookingListAPIView(APIView):
    """The centre's own booking queue, newest slot first.

    The centre app had no endpoint at all before this: the only booking APIs
    were the patient's own list and the admin's, neither of which a partner
    login can reach.
    """

    permission_classes = [IsProvider]

    def get(self, request):
        center = _center_for_provider(request.user)
        if center is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        auto_accept_overdue()
        qs = (
            DiagnosticBooking.objects.filter(center=center)
            .select_related("patient", "center")
            .prefetch_related("tests__category", "packages")
            # Nulls first, explicitly: a booking with no slot yet is the one the
            # centre has to act on, and it is also the one Postgres and SQLite
            # order differently. It is not sorted to the bottom of a long list.
            .order_by(
                F("scheduled_date").desc(nulls_first=True),
                F("scheduled_time").desc(nulls_first=True),
                "-created_at",
            )
        )
        status_filter = request.query_params.get("status")
        bucket = request.query_params.get("bucket")
        if status_filter:
            qs = qs.filter(status=status_filter)
        elif bucket:
            qs = apply_bucket(qs, bucket, BOOKING_BUCKETS)
        else:
            # The working queue. Everything was returned before — including
            # every booking the centre finished or cancelled — so the queue grew
            # forever and never drained. Finished rows are still reachable with
            # `?bucket=completed` / `?bucket=cancelled` / `?status=`.
            qs = qs.exclude(
                status__in=[
                    DiagnosticBookingStatus.COMPLETED,
                    DiagnosticBookingStatus.CANCELLED,
                ],
            )
        visit_type = request.query_params.get("visit_type")
        if visit_type:
            qs = qs.filter(visit_type=visit_type)
        return Response(
            DiagnosticBookingSerializer(
                qs,
                many=True,
                context={"request": request},
            ).data,
        )


class ProviderDiagnosticBookingDetailAPIView(APIView):
    """Read one booking, move its status, or attach its reports."""

    permission_classes = [IsProvider]

    def _booking_or_404(self, request, booking_id: int):
        center = _center_for_provider(request.user)
        if center is None:
            return None
        return (
            DiagnosticBooking.objects.filter(pk=booking_id, center=center)
            .select_related("patient", "center")
            .prefetch_related("tests__category", "packages")
            .first()
        )

    def _serialized(self, request, booking):
        return Response(
            DiagnosticBookingSerializer(booking, context={"request": request}).data,
        )

    def get(self, request, booking_id: int):
        booking = self._booking_or_404(request, booking_id)
        if booking is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return self._serialized(request, booking)

    def patch(self, request, booking_id: int):
        booking = self._booking_or_404(request, booking_id)
        if booking is None:
            return Response(status=status.HTTP_404_NOT_FOUND)

        update_fields = ["updated_at"]

        new_status = request.data.get("status")
        if new_status is not None:
            if new_status not in CENTER_ALLOWED_BOOKING_STATUSES:
                return Response(
                    {"detail": f"Centres cannot set status '{new_status}'."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            booking.status = new_status
            update_fields.append("status")

        # Report URLs from /api/uploads/, appended rather than replaced: a
        # second upload is another test's result, not a correction of the first.
        reports = request.data.get("reports")
        if reports is not None:
            if not isinstance(reports, list) or not all(
                isinstance(url, str) and url.strip() for url in reports
            ):
                return Response(
                    {"detail": "`reports` must be a list of upload URLs."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            booking.reports = [*booking.reports, *reports]
            update_fields.append("reports")

        if len(update_fields) == 1:
            return Response(
                {"detail": "Send `status`, `reports`, or both."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        booking.save(update_fields=update_fields)
        return self._serialized(request, booking)


class ProviderAppointmentVideoTokenAPIView(APIView):
    permission_classes = [IsProvider]

    def post(self, request, appointment_id: int):
        profile = _doctor_profile_for_provider(request.user)
        if not profile:
            return Response(status=status.HTTP_404_NOT_FOUND)
        appointment = get_object_or_404(Appointment, pk=appointment_id, doctor=profile)
        if not provider_can_join_video(appointment):
            return Response(
                {"detail": "Video call not available yet."},
                status=status.HTTP_403_FORBIDDEN,
            )
        from docatho_backend.healthcare.hms import HMSClient

        client = HMSClient()
        payload = mint_video_token(
            appointment,
            user=request.user,
            role=client.doctor_role,
        )
        # Minting here is what opens the room, and the patient's own join is
        # gated on it, so this push is the only way they learn the call has
        # started.
        _notify_call_started(appointment)
        return Response(payload)


class ProviderAppointmentVideoEndAPIView(APIView):
    """The doctor has left the room, so the consultation is over.

    Nothing else closed a video consultation: minting a token moves it to
    in_progress and no path ever stamped `video_ended_at` or completed it, so
    every online appointment stayed in_progress for good — the doctor's queue
    never cleared it and the patient could not rate it, because rating asks for
    a completed appointment. Only the doctor leaving ends it; a patient who
    drops out and rejoins is still in the same consultation.
    """

    permission_classes = [IsProvider]

    def post(self, request, appointment_id: int):
        profile = _doctor_profile_for_provider(request.user)
        if not profile:
            return Response(status=status.HTTP_404_NOT_FOUND)
        appointment = get_object_or_404(Appointment, pk=appointment_id, doctor=profile)
        if appointment.consultation_mode != ConsultationMode.ONLINE:
            return Response(
                {"detail": "Not a video consultation."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        now = timezone.now()
        update_fields = ["updated_at"]
        if appointment.video_ended_at is None:
            appointment.video_ended_at = now
            update_fields.append("video_ended_at")

        # Only in_progress completes. A cancelled or already-completed
        # consultation keeps the status it has — leaving the room twice must
        # not resurrect it or re-notify the patient.
        completed = appointment.status == AppointmentStatus.IN_PROGRESS
        if completed:
            appointment.status = AppointmentStatus.COMPLETED
            appointment.completed_at = now
            update_fields += ["status", "completed_at"]

        appointment.save(update_fields=update_fields)
        if completed:
            _notify_appointment_status_change(appointment, AppointmentStatus.COMPLETED)
        return Response(
            AppointmentSerializer(appointment, context={"request": request}).data,
        )


def _consultation_message_preview(message) -> str:
    if message.kind == ConsultationMessageKind.MISSED_CALL:
        return "Missed call"
    if message.kind == ConsultationMessageKind.FILE:
        return message.attachment_name or "Sent an attachment"
    body = (message.body or "").strip()
    # The push body is a preview, not the message: a long paragraph is clipped
    # by the OS anyway, and clipping here keeps the stored record honest.
    return body[:140]


def _notify_consultation_message(appointment, message) -> None:
    """Tell the other side of the thread that a message arrived.

    The doctor opens the conversation and the patient is not in the app, so
    without this the message sits unread until the patient happens to look.
    Whoever did not send it is the recipient — the same code serves a doctor
    opening the chat and a patient replying.
    """
    patient_sent = message.sender_id == appointment.patient_id
    if patient_sent:
        recipient = _provider_user_for(appointment)
        sender_label = appointment.patient.name
    else:
        recipient = appointment.patient
        sender_label = f"Dr. {appointment.doctor.provider.name}"
    if not recipient:
        return
    notify(
        recipient,
        NotificationType.CONSULTATION_MESSAGE,
        sender_label,
        _consultation_message_preview(message),
        data={
            "appointment_id": appointment.pk,
            "message_id": message.pk,
            "consultation_mode": appointment.consultation_mode,
            "patient_name": appointment.patient.name,
        },
    )


class ConsultationMessageSerializer(serializers.ModelSerializer):
    sender_name = serializers.CharField(source="sender.name", read_only=True)
    # Which side of the thread the bubble sits on. Derived rather than stored:
    # an admin posting on a doctor's behalf must still render as the doctor.
    is_from_patient = serializers.SerializerMethodField()

    def get_is_from_patient(self, obj):
        return obj.sender_id == obj.appointment.patient_id

    class Meta:
        model = ConsultationMessage
        fields = (
            "id",
            "kind",
            "body",
            "attachment_url",
            "attachment_name",
            "attachment_size",
            "reply_to",
            "sender",
            "sender_name",
            "is_from_patient",
            "read_at",
            "created_at",
        )
        read_only_fields = (
            "id",
            "sender",
            "sender_name",
            "is_from_patient",
            "created_at",
        )

    def to_representation(self, instance):
        """A `private:<key>` attachment is signed here, never stored signed."""
        data = super().to_representation(instance)
        data["attachment_url"] = signed_url(instance.attachment_url)
        return data

    def validate(self, attrs):
        kind = attrs.get("kind", ConsultationMessageKind.TEXT)
        body = (attrs.get("body") or "").strip()
        attachment = (attrs.get("attachment_url") or "").strip()
        # An empty text message is a blank bubble nobody can read; a file
        # message with no file is a download button that 404s.
        if kind == ConsultationMessageKind.TEXT and not body:
            raise serializers.ValidationError({"body": "Message cannot be empty."})
        if kind == ConsultationMessageKind.FILE and not attachment:
            raise serializers.ValidationError(
                {"attachment_url": "Attach a file or send this as a text message."},
            )
        return attrs


class ConsultationMessagesAPIView(APIView):
    """
    GET/POST the conversation attached to one appointment.

    Three roles can reach it and each sees only their own consultations: the
    patient it belongs to, the doctor taking it, and staff. Anyone else gets a
    404 rather than a 403, so the endpoint does not confirm that an
    appointment id exists to someone with no business knowing.
    """

    permission_classes = [permissions.IsAuthenticated]

    def _appointment_for(self, request, appointment_id: int) -> Appointment:
        appointment = get_object_or_404(
            Appointment.objects.select_related("patient", "doctor__provider__user"),
            pk=appointment_id,
        )
        user = request.user
        if user.is_staff:
            return appointment
        if appointment.patient_id == user.id:
            return appointment
        doctor_user_id = getattr(appointment.doctor.provider, "user_id", None)
        if doctor_user_id == user.id:
            return appointment
        raise Http404

    def get(self, request, appointment_id: int):
        appointment = self._appointment_for(request, appointment_id)
        messages = appointment.messages.select_related("sender").all()
        return Response(ConsultationMessageSerializer(messages, many=True).data)

    def post(self, request, appointment_id: int):
        appointment = self._appointment_for(request, appointment_id)
        # Reading the thread back is always allowed; writing to it is not.
        if not request.user.is_staff and not consultation_chat_is_open(appointment):
            return Response(
                {
                    "detail": (
                        "This consultation's chat is closed. Replies open 15 "
                        "minutes before the appointment and stay open for a "
                        "day after it finishes."
                    ),
                },
                status=status.HTTP_403_FORBIDDEN,
            )
        # The doctor opens the conversation. A patient who could post first was
        # pushing a doctor who had not decided to take the consultation by chat
        # at all.
        if (
            request.user.id == appointment.patient_id
            and not doctor_opened_thread(appointment)
        ):
            return Response(
                {"detail": "The doctor will start the conversation."},
                status=status.HTTP_403_FORBIDDEN,
            )
        serializer = ConsultationMessageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        message = serializer.save(appointment=appointment, sender=request.user)
        _notify_consultation_message(appointment, message)
        return Response(
            ConsultationMessageSerializer(message).data,
            status=status.HTTP_201_CREATED,
        )


class AdminDashboardStatsAPIView(APIView):
    permission_classes = [IsAdmin]

    def get(self, request):
        return Response(build_dashboard_stats(request.query_params))


class AdminPatientListAPIView(ListAPIView):
    permission_classes = [IsAdmin]
    serializer_class = AdminPatientSerializer
    pagination_class = GenericPaginationClass
    # OrderingFilter is a project-wide default backend; naming the list here
    # dropped it, so `?ordering=` was silently ignored on this endpoint.
    filter_backends = [
        DjangoFilterBackend,
        filters.SearchFilter,
        filters.OrderingFilter,
    ]
    filterset_fields = ["is_active", "device", "source"]
    search_fields = ["name", "phone", "email", "addresses__city"]
    ordering_fields = [
        "name",
        "date_joined",
        "last_active_at",
        "appointment_count",
        "order_count",
    ]

    def get_queryset(self):
        return (
            User.objects.filter(is_staff=False)
            .exclude(provider__isnull=False)
            .prefetch_related("addresses")
            .annotate(
                appointment_count=Count("appointments", distinct=True),
                order_count=Count("orders", distinct=True),
            )
            .order_by("-date_joined")
        )


class AdminDoctorListAPIView(ListAPIView):
    permission_classes = [IsAdmin]
    serializer_class = AdminDoctorSerializer
    pagination_class = GenericPaginationClass
    filter_backends = [
        DjangoFilterBackend,
        filters.SearchFilter,
        filters.OrderingFilter,
    ]
    filterset_fields = [
        "verification_status",
        "is_verified",
        "is_online",
        "clinic_city",
    ]
    search_fields = [
        "provider__name",
        "provider__specialty",
        "provider__user__phone",
        "clinic_name",
        "clinic_city",
    ]
    ordering_fields = [
        "provider__name",
        "provider__specialty",
        "clinic_city",
        "clinic_name",
        "experience_years",
        "rating_avg",
        "consultation_count",
        "is_online",
        "provider__user__last_active_at",
        "created_at",
    ]

    def get_queryset(self):
        return (
            DoctorProfile.objects.select_related("provider__user")
            .annotate(consultation_count=Count("appointments", distinct=True))
            .order_by("-created_at")
        )


class AdminDoctorVerificationAPIView(APIView):
    permission_classes = [IsAdmin]

    def patch(self, request, pk: int):
        doctor = get_object_or_404(DoctorProfile, pk=pk)
        action_name = request.data.get("action")
        if action_name == "approve":
            doctor.verification_status = VerificationStatus.APPROVED
            doctor.is_verified = True
        elif action_name == "reject":
            doctor.verification_status = VerificationStatus.REJECTED
            doctor.is_verified = False
        else:
            return Response(
                {"detail": "action must be approve or reject"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        doctor.save(update_fields=["verification_status", "is_verified", "updated_at"])
        return Response(AdminDoctorSerializer(doctor).data)


class AdminDoctorAvailabilityViewSet(viewsets.ModelViewSet):
    """Admin: manage any doctor's weekly slots.

    The provider app owns this for the doctor themselves; support had no way
    in at all, so "the clinic rang, they can't do Tuesdays any more" required
    a developer.
    """

    permission_classes = [IsAdmin]
    serializer_class = DoctorAvailabilitySerializer
    pagination_class = GenericPaginationClass
    queryset = DoctorAvailability.objects.select_related("doctor__provider")
    filterset_fields = ["doctor", "consultation_mode", "is_active"]
    ordering = ["day_of_week", "start_time"]

    def perform_create(self, serializer):
        doctor_id = self.request.data.get("doctor")
        doctor = get_object_or_404(DoctorProfile, pk=doctor_id)

        # `doctor` is injected here rather than declared on the serializer, so
        # DRF cannot build the UniqueTogetherValidator for the model's
        # unique_together and a repeat slot reached the database as an
        # IntegrityError — a 500 with a debug page in the body. The dashboard
        # guards this client-side, but only against the slot list it has
        # already loaded, so a stale drawer (or any other API client) could
        # still trigger it.
        data = serializer.validated_data
        clash = DoctorAvailability.objects.filter(
            doctor=doctor,
            day_of_week=data["day_of_week"],
            start_time=data["start_time"],
            consultation_mode=data.get(
                "consultation_mode",
                ConsultationMode.ONLINE,
            ),
        ).exists()
        if clash:
            raise serializers.ValidationError(
                {"start_time": "This doctor already has a slot at that time."},
            )

        serializer.save(doctor=doctor)


class ProviderAvailabilitySerializer(serializers.ModelSerializer):
    class Meta:
        model = ProviderAvailability
        fields = (
            "id",
            "day_of_week",
            "start_time",
            "end_time",
            "is_active",
        )


class AdminProviderAvailabilityViewSet(viewsets.ModelViewSet):
    """Admin: weekly hours for a lab, diagnostic centre or home-care agency."""

    permission_classes = [IsAdmin]
    serializer_class = ProviderAvailabilitySerializer
    pagination_class = GenericPaginationClass
    queryset = ProviderAvailability.objects.select_related("provider")
    filterset_fields = ["provider", "is_active"]
    ordering = ["day_of_week", "start_time"]

    def perform_create(self, serializer):
        provider_id = self.request.data.get("provider")
        provider = get_object_or_404(Provider, pk=provider_id)
        data = serializer.validated_data
        clash = ProviderAvailability.objects.filter(
            provider=provider,
            day_of_week=data["day_of_week"],
            start_time=data["start_time"],
        ).exists()
        if clash:
            raise serializers.ValidationError(
                {"start_time": "This centre already has a slot at that time."},
            )
        serializer.save(provider=provider)


class BlockedDateSerializer(serializers.ModelSerializer):
    class Meta:
        model = BlockedDate
        fields = ("id", "date", "reason")


class AdminBlockedDateViewSet(viewsets.ModelViewSet):
    """Admin: a doctor's days off.

    ``BlockedDate`` existed but nothing could write one — not the provider app,
    not the admin. Weekly slots therefore repeated forever, so a doctor on
    leave kept taking bookings for days they were away.
    """

    permission_classes = [IsAdmin]
    serializer_class = BlockedDateSerializer
    pagination_class = GenericPaginationClass
    queryset = BlockedDate.objects.select_related("doctor__provider")
    filterset_fields = ["doctor"]
    ordering = ["date"]

    def perform_create(self, serializer):
        doctor = get_object_or_404(
            DoctorProfile,
            pk=self.request.data.get("doctor"),
        )
        # `doctor` is injected rather than declared on the serializer, so DRF
        # cannot build the UniqueTogetherValidator for the model's
        # unique_together — a repeat date would reach the DB as an
        # IntegrityError, i.e. a 500 instead of a 400.
        if BlockedDate.objects.filter(
            doctor=doctor,
            date=serializer.validated_data["date"],
        ).exists():
            raise serializers.ValidationError(
                {"date": "This doctor is already blocked on that date."},
            )
        serializer.save(doctor=doctor)


class AdminPrescriptionSerializer(serializers.ModelSerializer):
    user_name = serializers.CharField(source="user.name", read_only=True)
    user_phone = serializers.CharField(source="user.phone", read_only=True)
    image_url = serializers.SerializerMethodField()
    order_count = serializers.SerializerMethodField()
    orders = serializers.SerializerMethodField()
    reviewed_by_name = serializers.CharField(
        source="reviewed_by.name",
        read_only=True,
        default=None,
    )

    class Meta:
        model = Prescription
        fields = (
            "id",
            "user",
            "user_name",
            "user_phone",
            "image_url",
            "status",
            "notes",
            "order_count",
            "orders",
            "reviewed_by_name",
            "reviewed_at",
            "created_at",
        )
        read_only_fields = (
            "id",
            "user",
            "created_at",
            "reviewed_at",
            "reviewed_by_name",
        )

    def get_image_url(self, obj) -> str | None:
        if not obj.image:
            return None
        return stored_file_url(obj.image, self.context.get("request"))

    def get_order_count(self, obj) -> int:
        return obj.orders.count()

    def get_orders(self, obj) -> list[dict]:
        """What this document is actually authorising.

        The reviewer used to see an image, a bare order count and nothing else
        — no line items and no drug schedule, which is the only fact that
        decides whether a prescription is required at all. Approving without
        them is approving a JPEG.
        """
        return [
            {
                "id": order.id,
                "order_number": order.order_number,
                "status": order.status,
                "total": str(order.total),
                "items": [
                    {
                        "id": item.id,
                        "name": item.medicine.name,
                        "schedule": item.medicine.schedule,
                        "quantity": item.quantity,
                        "prescription_required": item.prescription_required,
                    }
                    for item in order.items.all()
                ],
            }
            for order in obj.orders.all()
        ]


class AdminPrescriptionViewSet(viewsets.ModelViewSet):
    """Admin: the prescription review queue.

    Patients upload a prescription to clear the checkout gate on Schedule
    H/H1/X medicines, and ``Prescription.status`` defaults to *Pending
    review* — but nothing in the system ever set it to approved or rejected,
    and ``PrescriptionViewSet`` scopes its queryset to ``request.user``, so an
    admin listing prescriptions saw an empty list. Uploads had no reviewer.
    """

    permission_classes = [IsAdmin]
    serializer_class = AdminPrescriptionSerializer
    pagination_class = GenericPaginationClass
    queryset = Prescription.objects.select_related(
        "user", "reviewed_by"
    ).prefetch_related(
        "orders__items__medicine",
    )
    filterset_fields = ["status", "user"]
    search_fields = ["user__name", "user__phone", "notes"]
    ordering_fields = ["created_at", "status"]
    # Documents are uploaded by the patient and are evidence; an admin
    # reviews them, never edits or destroys them.
    http_method_names = ["get", "patch", "head", "options"]

    def perform_update(self, serializer):
        """Stamp who decided, and when.

        Only on a real decision — a PATCH that leaves the status pending (an
        admin saving a note mid-review) must not claim the document was
        reviewed.
        """
        decided = serializer.validated_data.get("status", serializer.instance.status)
        if decided != Prescription.Status.PENDING:
            serializer.save(
                reviewed_by=self.request.user,
                reviewed_at=timezone.now(),
            )
        else:
            serializer.save()


class AdminDoctorProfileSerializer(serializers.ModelSerializer):
    """Admin-editable clinical profile for a doctor.

    Identity (name, phone, email) belongs to the linked ``Provider`` and is
    edited through the partners endpoint, so it is read-only here — one field,
    one owner.
    """

    provider_id = serializers.IntegerField(source="provider.id", read_only=True)
    name = serializers.CharField(source="provider.name", read_only=True)
    # Writable, unlike name: it is the doctor's contact number *and* their
    # login (`USERNAME_FIELD = "phone"`), so support needs to correct a typo
    # here rather than send the doctor away to re-register.
    phone = serializers.CharField(source="provider.user.phone", required=False)
    specialty = serializers.CharField(source="provider.specialty", read_only=True)
    specialties = MedicalSpecialtySerializer(many=True, read_only=True)

    def validate_phone(self, value):
        """Refuse a number another account already answers to.

        `User.phone` is the login field but carries no unique constraint
        (auth.W004). `AdminLoginView` does `User.objects.get(phone=...)`, so a
        duplicate does not merely confuse the directory — it makes that query
        raise MultipleObjectsReturned and locks *both* accounts out with a 500.
        """
        phone = (value or "").strip()
        if not phone:
            msg = "A phone number is required."
            raise serializers.ValidationError(msg)

        clash = User.objects.filter(phone=phone)
        if self.instance is not None:
            clash = clash.exclude(pk=self.instance.provider.user_id)
        if clash.exists():
            msg = "Another account already uses this number."
            raise serializers.ValidationError(msg)
        return phone

    # The M2M was read-only in every serializer, so the dashboard's Specialties
    # manager wrote rows that nothing could ever attach to a doctor — and the
    # patient app's specialty browse returned an empty list forever.
    specialty_ids = serializers.PrimaryKeyRelatedField(
        source="specialties",
        queryset=MedicalSpecialty.objects.all(),
        many=True,
        required=False,
        write_only=True,
    )

    class Meta:
        model = DoctorProfile
        fields = (
            "id",
            "provider_id",
            "name",
            "phone",
            "specialty",
            "specialties",
            "specialty_ids",
            "biography",
            "qualifications",
            "qualifications_ug",
            "qualifications_pg",
            "experience_years",
            "languages",
            "fee_online",
            "fee_in_clinic",
            "fee_home_visit",
            "consultation_modes",
            "medical_reg_no",
            "clinic_name",
            "clinic_address",
            "clinic_city",
            "clinic_latitude",
            "clinic_longitude",
            "clinic_images",
            "profile_picture",
            # Admin-writable: no endpoint ever accepted these as uploads, so
            # onboarding a doctor meant approving them with no documents at all.
            "license_document",
            "degree_document",
            "is_online",
            "auto_accept_appointments",
            "verification_status",
            "is_verified",
            "rating_avg",
            "review_count",
            "created_at",
        )
        read_only_fields = (
            "id",
            "rating_avg",
            "review_count",
            "created_at",
        )
        # The columns hold up to 999.999999, so without bounds a swapped or
        # mistyped pair saves and the doctor sorts against a point off the map.
        extra_kwargs = {
            "clinic_latitude": {"min_value": -90, "max_value": 90},
            "clinic_longitude": {"min_value": -180, "max_value": 180},
        }

    def validate(self, attrs):
        """A pin is both coordinates or neither — half a pin sorts as no pin
        while the detail screen tries to draw it."""
        lat = attrs.get("clinic_latitude", getattr(self.instance, "clinic_latitude", None))
        lng = attrs.get("clinic_longitude", getattr(self.instance, "clinic_longitude", None))
        if (lat is None) != (lng is None):
            raise serializers.ValidationError(
                {"clinic_latitude": "Set latitude and longitude together, or clear both."},
            )
        return attrs

    def update(self, instance, validated_data):
        """Keep `Provider.specialty` in step with the specialties M2M.

        The apps render `provider.specialty` — a free-text CharField — on the
        doctor card and detail header, while the browse filter matches on the
        M2M. They are edited on different screens, so a doctor filed under
        "Dermatologist" could display "Cardiologist" indefinitely. Deriving one
        from the other on save leaves a single place to get it wrong.
        """
        # `source="provider.user.phone"` nests into validated_data as
        # {"provider": {"user": {"phone": ...}}}, which ModelSerializer.update
        # cannot write — it would try to set a `provider` attribute on the
        # profile. Pull it out and save the owning row directly.
        provider_data = validated_data.pop("provider", {})
        phone = (provider_data.get("user") or {}).get("phone")
        if phone:
            user = instance.provider.user
            user.phone = phone
            user.save(update_fields=["phone"])

        if (
            "qualifications_ug" in validated_data
            or "qualifications_pg" in validated_data
        ):
            ug = validated_data.get("qualifications_ug", instance.qualifications_ug)
            pg = validated_data.get("qualifications_pg", instance.qualifications_pg)
            validated_data["qualifications"] = list(ug or []) + list(pg or [])

        doctor = super().update(instance, validated_data)
        if "specialties" in validated_data:
            names = list(doctor.specialties.values_list("name", flat=True))
            label = ", ".join(names)
            if label and doctor.provider.specialty != label:
                doctor.provider.specialty = label[:255]
                doctor.provider.save(update_fields=["specialty"])
        return doctor


class AdminDoctorDetailAPIView(RetrieveUpdateDestroyAPIView):
    """Admin: read, edit or remove one doctor's clinical profile."""

    permission_classes = [IsAdmin]
    serializer_class = AdminDoctorProfileSerializer
    queryset = DoctorProfile.objects.select_related("provider__user")

    def destroy(self, request, *args, **kwargs):
        doctor = self.get_object()
        # Appointment.doctor cascades. Deleting a doctor who has consulted
        # would silently erase those consultations — including completed ones
        # holding prescription notes. Refuse, and point at the reversible move.
        booked = Appointment.objects.filter(doctor=doctor).count()
        if booked:
            return Response(
                {
                    "detail": (
                        f"This doctor has {booked} appointment(s). Deleting them "
                        f"would erase that history. Set them offline or reject "
                        f"their verification instead."
                    ),
                },
                status=status.HTTP_409_CONFLICT,
            )
        return super().destroy(request, *args, **kwargs)


class AdminPatientSerializerWritable(AdminPatientSerializer):
    """Same shape as the list, but the contactable fields accept writes."""

    class Meta(AdminPatientSerializer.Meta):
        read_only_fields = ("id", "phone", "date_joined")


class AdminPatientDetailAPIView(RetrieveUpdateDestroyAPIView):
    """Admin: read, correct or deactivate one patient."""

    permission_classes = [IsAdmin]
    serializer_class = AdminPatientSerializerWritable
    queryset = User.objects.filter(is_staff=False)

    def get_queryset(self):
        return User.objects.filter(is_staff=False).annotate(
            appointment_count=Count("appointments", distinct=True),
            order_count=Count("orders", distinct=True),
        )

    def destroy(self, request, *args, **kwargs):
        patient = self.get_object()
        # Orders, appointments and payment transactions all cascade off the
        # user. A patient with history is deactivated, never erased: the
        # records are clinical and financial, and "delete the customer" must
        # not quietly mean "delete the evidence".
        if patient.appointment_count or patient.order_count:
            if patient.is_active:
                patient.is_active = False
                patient.save(update_fields=["is_active"])
            return Response(
                {
                    "detail": "Patient deactivated. Their orders and consultations are kept.",
                    "deactivated": True,
                },
                status=status.HTTP_200_OK,
            )
        return super().destroy(request, *args, **kwargs)


class AdminDiagnosticBookingSerializer(DiagnosticBookingSerializer):
    class Meta(DiagnosticBookingSerializer.Meta):
        # Admins reschedule and re-price bookings; only the identity and the
        # audit timestamp are fixed.
        read_only_fields = ("id", "created_at")


class AdminDiagnosticBookingViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAdmin]
    serializer_class = AdminDiagnosticBookingSerializer
    pagination_class = GenericPaginationClass
    queryset = DiagnosticBooking.objects.prefetch_related(
        "tests",
        "packages",
    ).select_related("patient", "center")
    filterset_fields = [
        "status",
        "patient",
        "kind",
        "center",
        "visit_type",
        "center__city",
    ]
    # `tests__name` spans a many-to-many, so a booking with three matching
    # tests would be returned three times; DRF's SearchFilter detects that
    # and applies .distinct() for us.
    search_fields = [
        "patient__name",
        "patient__phone",
        "tests__name",
        "center__name",
        "center__city",
    ]
    ordering_fields = [
        "id",
        "created_at",
        "scheduled_date",
        "total_amount",
        "status",
        "visit_type",
        "center__name",
        "center__city",
        "patient__name",
    ]
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_queryset(self):
        return apply_bucket(
            super().get_queryset(),
            self.request.query_params.get("bucket"),
            BOOKING_BUCKETS,
        )

    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        old_status = instance.status
        response = super().partial_update(request, *args, **kwargs)
        instance.refresh_from_db()
        if instance.status != old_status:
            _notify_diagnostic_booking_status_change(instance, instance.status)
        return response
