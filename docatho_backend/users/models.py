from typing import ClassVar

from django.contrib.auth.models import AbstractUser
from django.db import models
from django.db.models import CharField
from django.db.models import EmailField
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from phonenumber_field.modelfields import PhoneNumberField

from docatho_backend.masters.models import BaseModel

from .managers import UserManager


class User(AbstractUser):
    """
    Default custom user model for docatho_backend.
    If adding fields that need to be filled at user signup,
    check forms.SignupForm and forms.SocialSignupForms accordingly.
    """

    # First and last name do not cover name patterns around the globe
    name = CharField(_("Name of User"), blank=True, max_length=255)
    first_name = None  # type: ignore[assignment]
    last_name = None  # type: ignore[assignment]
    email = EmailField(_("email address"), blank=True, null=True, unique=True)
    username = None  # type: ignore[assignment]
    phone = PhoneNumberField(_("Phone Number"), blank=False)
    dob = models.DateField(_("Date of Birth"), blank=True, null=True)

    # Shown beside the age on every provider-facing patient card ("28 y •
    # Female"). Blank is a real answer here — the patient apps do not force it —
    # so the clients render the age alone rather than guessing.
    GENDER_CHOICES = [("male", "Male"), ("female", "Female"), ("other", "Other")]
    gender = CharField(
        _("Gender"),
        max_length=10,
        choices=GENDER_CHOICES,
        blank=True,
        default="",
    )
    # A stored URL rather than an ImageField, matching
    # `DoctorProfile.profile_picture`: bytes go to storage through
    # /api/uploads/ and only the address is kept. CharField because that
    # endpoint answers with a relative "/media/..." path on local disk, which
    # URLField rejects.
    profile_picture = CharField(
        _("Profile Picture"),
        max_length=500,
        blank=True,
        default="",
    )

    # Where this account came from and what it last signed in on. The admin
    # profile screens show all three, and support asks for the platform before
    # anything else. Written by the app on login, never by the dashboard.
    DEVICE_CHOICES = [("android", "Android"), ("ios", "iOS"), ("web", "Web")]
    device = CharField(
        _("Last device"),
        max_length=16,
        choices=DEVICE_CHOICES,
        blank=True,
        default="",
    )
    source = CharField(
        _("Acquisition source"),
        max_length=64,
        blank=True,
        default="",
    )
    last_active_at = models.DateTimeField(_("Last active"), null=True, blank=True)

    USERNAME_FIELD = "phone"
    REQUIRED_FIELDS = []

    objects: ClassVar[UserManager] = UserManager()

    @property
    def address(self):
        """Preferred delivery address: the default one, else the most recent."""
        return self.addresses.filter(is_default=True).first() or self.addresses.first()

    @property
    def age(self) -> int | None:
        """Whole years since `dob`, or None when no date of birth is on file.

        Computed rather than stored: an age column is wrong from the day after
        it is written, and every screen that shows one shows it beside a name
        the serializer is already fetching.
        """
        if self.dob is None:
            return None
        today = timezone.localdate()
        had_birthday = (today.month, today.day) >= (self.dob.month, self.dob.day)
        return today.year - self.dob.year - (0 if had_birthday else 1)

    def __str__(self) -> str:
        """Return a plain string for the user suitable for display in admin and logs.

        Prefer the E.164 form of the phone number if available, otherwise fall
        back to the user's name, then id.
        """
        phone = getattr(self, "phone", None)
        if phone is not None:
            # PhoneNumberField yields a PhoneNumber object; prefer as_e164
            phone_e164 = getattr(phone, "as_e164", None)
            if phone_e164:
                return phone_e164
            return str(phone)

        if self.name:
            return self.name

        return str(getattr(self, "id", ""))

    def get_absolute_url(self) -> str:
        """Get URL for user's detail view.

        Returns:
            str: URL for user detail.

        """
        return reverse("users:detail", kwargs={"pk": self.pk})


class PhoneOtp(BaseModel):
    """Stores OTP codes for mobile authentication flows."""

    # Use PhoneNumberField so phone objects are stored in canonical form.
    phone_number = PhoneNumberField(max_length=32, unique=True, db_index=True)
    otp = models.CharField(max_length=8)

    class Meta(BaseModel.Meta):
        ordering = ["-updated_at"]
        verbose_name = "Phone OTP"
        verbose_name_plural = "Phone OTPs"

    def __str__(self) -> str:  # pragma: no cover
        # PhoneNumberField returns a PhoneNumber object; prefer .as_e164 when available
        phone_repr = getattr(self.phone_number, "as_e164", None)
        if phone_repr is None:
            phone_repr = str(self.phone_number)
        return f"PhoneOtp<{phone_repr}>{self.otp}"

    def refresh_code(self, otp: str) -> None:
        self.otp = otp
        self.save(update_fields=["otp", "updated_at"])


class Address(BaseModel):
    """Stores user addresses."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="addresses")
    address_line1 = models.CharField(max_length=255)
    address_line2 = models.CharField(max_length=255, blank=True, null=True)
    city = models.CharField(max_length=100)
    landmark = models.CharField(max_length=255, blank=True, null=True)
    state = models.CharField(max_length=100)
    postal_code = models.CharField(max_length=20)
    country = models.CharField(max_length=100)
    # Where the address actually is. Same precision as `Provider.latitude` so a
    # delivery address and a centre can be compared directly. Null means the
    # patient typed the address by hand and never dropped a pin — not (0, 0).
    latitude = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
    )
    longitude = models.DecimalField(
        max_digits=9,
        decimal_places=6,
        null=True,
        blank=True,
    )
    is_default = models.BooleanField(default=False)

    class Meta(BaseModel.Meta):
        ordering = ["-is_default", "-updated_at"]
        verbose_name = "Address"
        verbose_name_plural = "Addresses"

    def __str__(self) -> str:
        return f"Address<{self.pk}> {self.address_line1}, {self.city}"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        # Enforce a single default per user.
        if self.is_default:
            Address.objects.filter(user=self.user).exclude(pk=self.pk).update(
                is_default=False,
            )


class Banner(BaseModel):
    """A promotional card in the user app's home carousel.

    Managed from the Django admin for now; the dashboard upload screen is a
    separate, later feature. The image lands under `media/uploads/`, which is
    the publicly readable prefix of the media bucket.
    """

    image = models.ImageField(upload_to="uploads/banners/")
    link = models.CharField(
        max_length=200,
        default="/doctors",
        help_text="App screen the banner opens, e.g. /doctors, /tests, /medicines.",
    )
    title = models.CharField(max_length=120, blank=True, default="")
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta(BaseModel.Meta):
        ordering = ["order", "id"]

    def __str__(self) -> str:
        return self.title or f"Banner {self.pk}"
