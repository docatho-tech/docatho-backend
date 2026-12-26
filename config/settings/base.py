# ruff: noqa: ERA001, E501
"""Base settings to build other settings files upon."""

import environ
from decouple import config

# Set up root and apps directory using environ
ROOT_DIR = environ.Path(__file__) - 3
APPS_DIR = ROOT_DIR.path("docatho_backend")
env = environ.Env()

READ_DOT_ENV_FILE = config("DJANGO_READ_DOT_ENV_FILE", default=False)
if READ_DOT_ENV_FILE:
    # OS environment variables take precedence over variables from .env
    env.read_env(str(ROOT_DIR.path(".env")))

# GENERAL
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#debug
DEBUG = env.bool("DJANGO_DEBUG", False)

# razorpay settings
# RZP_TEST_* are the original names and still work; RAZORPAY_KEY_* is what a
# live-key environment should set, since "TEST" in the name of the variable
# holding a live secret is how the wrong keys get deployed. Production refuses
# to start with either pair blank — an empty key is a 401 at checkout, i.e. a
# patient who cannot pay and no error anyone sees.
RAZORPAY_KEY_ID = env("RAZORPAY_KEY_ID", default=env("RZP_TEST_ID", default=""))
RAZORPAY_KEY_SECRET = env("RAZORPAY_KEY_SECRET", default=env("RZP_TEST_SECRET", default=""))
RAZORPAY_WEBHOOK_SECRET = env("RZP_WEBHOOK_SECRET", default="")

# E-Pharmacy settings
# ------------------------------------------------------------------------------
# How long a partner has to answer a request before the platform accepts it for
# them. Both apps show the remaining time as a banner on the request, so the
# number here is the one the patient is promised.
#
# Zero disables it: no banner, no sweep, requests wait for a human forever.
# That is the default deliberately. Switching auto-accept on retroactively
# confirms every request already older than the window — on a live database
# that is a bulk change to real bookings, made by the first partner who opens
# their queue. Turn it on when the business has decided the window, not as a
# side effect of a deploy.
AUTO_ACCEPT_MINUTES = env.int("AUTO_ACCEPT_MINUTES", default=0)

# ------------------------------------------------------------------------------
# Platform commission taken from each order's item subtotal, as a percentage.
PHARMACY_COMMISSION_PERCENT = env.float("PHARMACY_COMMISSION_PERCENT", default=10.0)
# Flat delivery fee applied at checkout (INR).
PHARMACY_DELIVERY_FEE = env.float("PHARMACY_DELIVERY_FEE", default=0.0)
# Promotional discount applied to every order's subtotal, as a percentage.
PHARMACY_ORDER_DISCOUNT_PERCENT = env.float(
    "PHARMACY_ORDER_DISCOUNT_PERCENT",
    default=15.0,
)
# Delivery backend for notifications. The console backend only logs, so every
# deployment that wants a phone to light up must point this at the Expo one —
# production.py does. Tests keep the console default: no HTTP from a test run.
NOTIFICATION_BACKEND = env(
    "NOTIFICATION_BACKEND",
    default="docatho_backend.notifications.services.ConsoleNotificationService",
)
# Optional. Expo accepts unauthenticated sends; an access token is only needed
# once "enhanced push security" is switched on for the Expo project.
EXPO_ACCESS_TOKEN = env("EXPO_ACCESS_TOKEN", default="")

# Healthcare AI (optional OpenAI fallback)
OPENAI_API_KEY = env("OPENAI_API_KEY", default="")
OPENAI_MODEL = env("OPENAI_MODEL", default="gpt-4o-mini")

# Gemini powers Doc AI when a key is set; it takes precedence over OpenAI, and
# with neither key the service answers from its local rule table. Server-side
# only — the key never reaches a client. See healthcare/ai_service.py for the
# guardrails every model answer passes through.
GEMINI_API_KEY = env("GEMINI_API_KEY", default="")
# gemini-3.5-flash-lite answers in ~1s on this key (checked 2026-12-26).
# gemini-3.8-flash hangs past 90s and 2.5-flash is 404 "no longer available to
# new users", so do not switch back without a curl first.
GEMINI_MODEL = env("GEMINI_MODEL", default="gemini-3.5-flash-lite")

# 100ms video consultations
HMS_APP_ACCESS_KEY = env("HMS_APP_ACCESS_KEY", default="")
HMS_APP_SECRET = env("HMS_APP_SECRET", default="")
HMS_TEMPLATE_ID = env("HMS_TEMPLATE_ID", default="")
HMS_PATIENT_ROLE = env("HMS_PATIENT_ROLE", default="guest")
HMS_DOCTOR_ROLE = env("HMS_DOCTOR_ROLE", default="host")
# 100ms app subdomain — only used to build browser-joinable prebuilt URLs
# (https://<subdomain>.app.100ms.live/meeting/<room-code>) for E2E and support.
HMS_SUBDOMAIN = env("HMS_SUBDOMAIN", default="")
# A fake, unjoinable token is a development convenience. In production an
# unconfigured 100ms has to fail the video-token request honestly — handing the
# app a token no room will accept surfaces as "the video call is broken", which
# is a much longer debug than a 503 that says the service is not configured.
# Deliberately not a startup check: a missing key must break video, not the API.
HMS_ALLOW_MOCK_TOKENS = env.bool("HMS_ALLOW_MOCK_TOKENS", default=DEBUG)

# Google Places, for the delivery-address search. Server-side on purpose — see
# docatho_backend/users/places.py. Restrict the key to this box's IP and to the
# Places API; unset, address search falls back to the phone's own geocoder.
GOOGLE_PLACES_API_KEY = env("GOOGLE_PLACES_API_KEY", default="")

# Local time zone. Choices are
# http://en.wikipedia.org/wiki/List_of_tz_zones_by_name
# though not all of them may be available with every OS.
# In Windows, this must be set to your system time zone.
TIME_ZONE = "Asia/Kolkata"
# https://docs.djangoproject.com/en/dev/ref/settings/#language-code
LANGUAGE_CODE = "en-us"
# https://docs.djangoproject.com/en/dev/ref/settings/#languages
# from django.utils.translation import gettext_lazy as _
# LANGUAGES = [
#     ('en', _('English')),
#     ('fr-fr', _('French')),
#     ('pt-br', _('Portuguese')),
# ]
# https://docs.djangoproject.com/en/dev/ref/settings/#site-id
SITE_ID = 1
# https://docs.djangoproject.com/en/dev/ref/settings/#use-i18n
USE_I18N = True
# https://docs.djangoproject.com/en/dev/ref/settings/#use-tz
USE_TZ = True
# https://docs.djangoproject.com/en/dev/ref/settings/#locale-paths
LOCALE_PATHS = [str(ROOT_DIR.path("locale"))]

# DATABASES
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#databases

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env("POSTGRES_DB"),
        "USER": env("POSTGRES_USER"),
        "PASSWORD": env("POSTGRES_PASSWORD"),
        "HOST": env("POSTGRES_HOST"),
        "PORT": env("POSTGRES_PORT"),
    },
}
DATABASES["default"]["ATOMIC_REQUESTS"] = True
# https://docs.djangoproject.com/en/stable/ref/settings/#std:setting-DEFAULT_AUTO_FIELD
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# URLS
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#root-urlconf
ROOT_URLCONF = "config.urls"
# https://docs.djangoproject.com/en/dev/ref/settings/#wsgi-application
WSGI_APPLICATION = "config.wsgi.application"

# APPS
# ------------------------------------------------------------------------------
DJANGO_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.sites",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # "django.contrib.humanize", # Handy template tags
    "django.contrib.admin",
    "django.forms",
]
THIRD_PARTY_APPS = [
    "crispy_forms",
    "crispy_bootstrap5",
    "allauth",
    "allauth.account",
    "allauth.mfa",
    "allauth.socialaccount",
    "rest_framework",
    "rest_framework.authtoken",
    "corsheaders",
    "drf_spectacular",
    "phonenumber_field",
    "django_filters",
    "django_celery_beat",
]

LOCAL_APPS = [
    "docatho_backend.users",
    "docatho_backend.providers",
    "docatho_backend.medicines",
    "docatho_backend.orders",
    "docatho_backend.cart",
    "docatho_backend.notifications",
    "docatho_backend.healthcare",
    # Your stuff: custom apps go here
]
# https://docs.djangoproject.com/en/dev/ref/settings/#installed-apps
INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

# MIGRATIONS
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#migration-modules
MIGRATION_MODULES = {"sites": "docatho_backend.contrib.sites.migrations"}

# AUTHENTICATION
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#authentication-backends
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]
# https://docs.djangoproject.com/en/dev/ref/settings/#auth-user-model
AUTH_USER_MODEL = "users.User"
# https://docs.djangoproject.com/en/dev/ref/settings/#login-redirect-url
LOGIN_REDIRECT_URL = "users:redirect"
# https://docs.djangoproject.com/en/dev/ref/settings/#login-url
LOGIN_URL = "account_login"

# PASSWORDS
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#password-hashers
PASSWORD_HASHERS = [
    # https://docs.djangoproject.com/en/dev/topics/auth/passwords/#using-argon2-with-django
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
    "django.contrib.auth.hashers.BCryptSHA256PasswordHasher",
]
# https://docs.djangoproject.com/en/dev/ref/settings/#auth-password-validators
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# MIDDLEWARE
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#middleware
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "allauth.account.middleware.AccountMiddleware",
]

# STATIC
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#static-root
STATIC_URL = "/static/"
STATIC_ROOT = "/var/www/docatho/static"

# https://docs.djangoproject.com/en/dev/ref/contrib/staticfiles/#std:setting-STATICFILES_DIRS
STATICFILES_DIRS = [str(APPS_DIR.path("static"))]
# https://docs.djangoproject.com/en/dev/ref/contrib/staticfiles/#staticfiles-finders
STATICFILES_FINDERS = [
    "django.contrib.staticfiles.finders.FileSystemFinder",
    "django.contrib.staticfiles.finders.AppDirectoriesFinder",
]

# MEDIA
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#media-root
MEDIA_ROOT = str(APPS_DIR.path("static"))
# https://docs.djangoproject.com/en/dev/ref/settings/#media-url
MEDIA_URL = "/media/"

# Medical documents — prescription PDFs, lab reports — do not go in the public
# prefix. They live under `private-media/`, which no bucket policy grants read
# on, and are addressed by short-lived presigned URLs instead (see
# `healthcare/private_media.py`). `AWS_QUERYSTRING_AUTH = False` stays as it is:
# it is what keeps every product image URL already in the database working.
#
# No `default_acl`: the bucket has Object Ownership = bucket owner enforced, so
# a per-object ACL is rejected outright — the prefix is private because nothing
# grants it, not because each object says so.
PRIVATE_MEDIA_LOCATION = "private-media"
#: Long enough to open a PDF, short enough that a leaked link is worthless.
PRIVATE_MEDIA_URL_EXPIRY = env.int("PRIVATE_MEDIA_URL_EXPIRY", default=300)
PRIVATE_S3_STORAGE = {
    "BACKEND": "storages.backends.s3.S3Storage",
    "OPTIONS": {
        "location": PRIVATE_MEDIA_LOCATION,
        "file_overwrite": False,
        "querystring_auth": True,
        "querystring_expire": PRIVATE_MEDIA_URL_EXPIRY,
    },
}

# Uploaded media goes to S3 whenever AWS credentials are configured, whichever
# settings module is in use.
#
# The server runs `config.settings.local`, so without this every prescription,
# doctor photo and product image landed on that one box's disk: not backed up,
# not replicated, and gone with the instance. Keying off the credentials rather
# than the settings module means a developer with no AWS keys still writes to
# ./static and needs no setup, while any deployment that has them uses the
# bucket. `config.settings.production` sets its own STORAGES afterwards and is
# unaffected either way.
#
# Static files are deliberately left alone: moving them would make every deploy
# depend on `collectstatic` reaching S3, which is a bigger change than "put the
# uploads somewhere durable".
# Disk by default, so a developer with no AWS keys still has a "private" alias
# to resolve. There is nothing to sign on a local filesystem — the separation is
# the prefix, and the real guarantee only exists on S3.
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
    "private": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
        "OPTIONS": {
            "location": f"{MEDIA_ROOT}/{PRIVATE_MEDIA_LOCATION}",
            "base_url": f"{MEDIA_URL}{PRIVATE_MEDIA_LOCATION}/",
        },
    },
}

AWS_ACCESS_KEY_ID = env("DJANGO_AWS_ACCESS_KEY_ID", default="")
if AWS_ACCESS_KEY_ID:
    AWS_SECRET_ACCESS_KEY = env("DJANGO_AWS_SECRET_ACCESS_KEY")
    AWS_STORAGE_BUCKET_NAME = env("DJANGO_AWS_STORAGE_BUCKET_NAME")
    AWS_S3_REGION_NAME = env("DJANGO_AWS_S3_REGION_NAME", default=None)
    AWS_S3_CUSTOM_DOMAIN = env("DJANGO_AWS_S3_CUSTOM_DOMAIN", default=None)
    # Unsigned URLs: these are addresses stored in the database and rendered by
    # three clients, so they must not expire. Objects under media/ therefore
    # have to be publicly readable via a bucket policy.
    AWS_QUERYSTRING_AUTH = False
    _AWS_EXPIRY = 60 * 60 * 24 * 7
    AWS_S3_OBJECT_PARAMETERS = {
        "CacheControl": f"max-age={_AWS_EXPIRY}, s-maxage={_AWS_EXPIRY}, must-revalidate",
    }
    STORAGES = {
        "default": {
            "BACKEND": "storages.backends.s3.S3Storage",
            "OPTIONS": {"location": "media", "file_overwrite": False},
        },
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
        },
        "private": PRIVATE_S3_STORAGE,
    }
    _aws_domain = (
        AWS_S3_CUSTOM_DOMAIN or f"{AWS_STORAGE_BUCKET_NAME}.s3.amazonaws.com"
    )
    MEDIA_URL = f"https://{_aws_domain}/media/"

# TEMPLATES
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#templates
TEMPLATES = [
    {
        # https://docs.djangoproject.com/en/dev/ref/settings/#std:setting-TEMPLATES-BACKEND
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        # https://docs.djangoproject.com/en/dev/ref/settings/#dirs
        "DIRS": [str(APPS_DIR.path("templates"))],
        # https://docs.djangoproject.com/en/dev/ref/settings/#app-dirs
        "APP_DIRS": True,
        "OPTIONS": {
            # https://docs.djangoproject.com/en/dev/ref/settings/#template-context-processors
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.template.context_processors.i18n",
                "django.template.context_processors.media",
                "django.template.context_processors.static",
                "django.template.context_processors.tz",
                "django.contrib.messages.context_processors.messages",
                "docatho_backend.users.context_processors.allauth_settings",
            ],
        },
    },
]

# https://docs.djangoproject.com/en/dev/ref/settings/#form-renderer
FORM_RENDERER = "django.forms.renderers.TemplatesSetting"

# http://django-crispy-forms.readthedocs.io/en/latest/install.html#template-packs
CRISPY_TEMPLATE_PACK = "bootstrap5"
CRISPY_ALLOWED_TEMPLATE_PACKS = "bootstrap5"

# FIXTURES
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#fixture-dirs
FIXTURE_DIRS = [str(APPS_DIR.path("fixtures"))]

# SECURITY
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#session-cookie-httponly
SESSION_COOKIE_HTTPONLY = True
# https://docs.djangoproject.com/en/dev/ref/settings/#csrf-cookie-httponly
CSRF_COOKIE_HTTPONLY = True
# https://docs.djangoproject.com/en/dev/ref/settings/#x-frame-options
X_FRAME_OPTIONS = "DENY"

# EMAIL
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#email-backend
EMAIL_BACKEND = env(
    "DJANGO_EMAIL_BACKEND",
    default="django.core.mail.backends.smtp.EmailBackend",
)
# https://docs.djangoproject.com/en/dev/ref/settings/#email-timeout
EMAIL_TIMEOUT = 5

# ADMIN
# ------------------------------------------------------------------------------
# Django Admin URL.
ADMIN_URL = "admin/"
# https://docs.djangoproject.com/en/dev/ref/settings/#admins
ADMINS = [("""Daniel Roy Greenfeld""", "daniel-roy-greenfeld@example.com")]
# https://docs.djangoproject.com/en/dev/ref/settings/#managers
MANAGERS = ADMINS
# https://cookiecutter-django.readthedocs.io/en/latest/settings.html#other-environment-settings
# Force the `admin` sign in process to go through the `django-allauth` workflow
DJANGO_ADMIN_FORCE_ALLAUTH = env.bool("DJANGO_ADMIN_FORCE_ALLAUTH", default=False)

# LOGGING
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#logging
# See https://docs.djangoproject.com/en/dev/topics/logging for
# more details on how to customize your logging configuration.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "%(levelname)s %(asctime)s %(module)s %(process)d %(thread)d %(message)s",
        },
    },
    "handlers": {
        "console": {
            "level": "DEBUG",
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
    },
    "root": {"level": "INFO", "handlers": ["console"]},
}

REDIS_URL = env("REDIS_URL", default="redis://localhost:6379/0")
REDIS_SSL = REDIS_URL.startswith("rediss://")


# django-allauth
# ------------------------------------------------------------------------------
ACCOUNT_ALLOW_REGISTRATION = env.bool("DJANGO_ACCOUNT_ALLOW_REGISTRATION", True)
# https://docs.allauth.org/en/latest/account/configuration.html
ACCOUNT_LOGIN_METHODS = {"email"}
# https://docs.allauth.org/en/latest/account/configuration.html
ACCOUNT_SIGNUP_FIELDS = ["email*", "password1*", "password2*"]
# https://docs.allauth.org/en/latest/account/configuration.html
ACCOUNT_USER_MODEL_USERNAME_FIELD = None
# https://docs.allauth.org/en/latest/account/configuration.html
ACCOUNT_EMAIL_VERIFICATION = "mandatory"
# https://docs.allauth.org/en/latest/account/configuration.html
ACCOUNT_ADAPTER = "docatho_backend.users.adapters.AccountAdapter"
# https://docs.allauth.org/en/latest/account/forms.html
ACCOUNT_FORMS = {"signup": "docatho_backend.users.forms.UserSignupForm"}
# https://docs.allauth.org/en/latest/socialaccount/configuration.html
SOCIALACCOUNT_ADAPTER = "docatho_backend.users.adapters.SocialAccountAdapter"
# https://docs.allauth.org/en/latest/socialaccount/configuration.html
SOCIALACCOUNT_FORMS = {"signup": "docatho_backend.users.forms.UserSocialSignupForm"}

# django-rest-framework
# -------------------------------------------------------------------------------
# django-rest-framework - https://www.django-rest-framework.org/api-guide/settings/
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "rest_framework.authentication.TokenAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ),
    # Secure by default: every endpoint requires authentication unless it
    # explicitly opts out with permission_classes = [AllowAny] (pre-auth
    # endpoints: send-otp / verify-otp / register / admin-login / dashboard).
    "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticated",),
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    # Only the Places proxy is throttled, and only because every call through
    # it costs money at Google. A patient typing an address makes a handful of
    # calls a minute; this stops one account from running up the bill.
    # Only the paid/metered endpoints are throttled. Places costs money at
    # Google per keystroke-burst; Doc AI costs money per message at Gemini and
    # is the one endpoint where a loop could also flood a patient with model
    # output — hence a tight burst limit and a daily cap on top of it.
    "DEFAULT_THROTTLE_RATES": {
        "places": "60/min",
        "ai_chat_burst": "8/min",
        "ai_chat_day": "60/day",
    },
    "DEFAULT_FILTER_BACKENDS": (
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ),
}

# django-cors-headers - https://github.com/adamchainz/django-cors-headers#setup
# CORS_URLS_REGEX = r"^/api/.*$"

CORS_ALLOW_METHODS = [
    "DELETE",
    "GET",
    "OPTIONS",
    "PATCH",
    "POST",
    "PUT",
]
CORS_ALLOW_HEADERS = [
    "accept",
    "accept-encoding",
    "authorization",
    "content-type",
    "dnt",
    "origin",
    "user-agent",
    "x-csrftoken",
    "x-requested-with",
]

# CORS
CORS_ALLOWED_ORIGINS = [
    "http://127.0.0.1:5173",
    "http://localhost:5173",
]

CORS_ORIGIN_ALLOW_ALL = True
CORS_ALLOW_CREDENTIALS = False


# By Default swagger ui is available only to admin user(s). You can change permission classes to change that
# See more configuration options at https://drf-spectacular.readthedocs.io/en/latest/settings.html#settings
SPECTACULAR_SETTINGS = {
    "TITLE": "docatho_backend API",
    "DESCRIPTION": "Documentation of API endpoints of docatho_backend",
    "VERSION": "1.0.0",
    "SERVE_PERMISSIONS": ["rest_framework.permissions.IsAdminUser"],
    "SCHEMA_PATH_PREFIX": "/api/",
}


# Celery
# ------------------------------------------------------------------------------
# https://docs.celeryq.dev/en/stable/userguide/configuration.html
if USE_TZ:
    # https://docs.celeryq.dev/en/stable/userguide/configuration.html#std:setting-timezone
    CELERY_TIMEZONE = TIME_ZONE
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#std:setting-broker_url
CELERY_BROKER_URL = env("CELERY_BROKER_URL", default=REDIS_URL)
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#std:setting-result_backend
CELERY_RESULT_BACKEND = env("CELERY_RESULT_BACKEND", default=REDIS_URL)
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#std:setting-result_extended
CELERY_RESULT_EXTENDED = True
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#result-backend-always-retry
# https://github.com/celery/celery/pull/6122
CELERY_RESULT_BACKEND_ALWAYS_RETRY = True
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#result-backend-max-retries
CELERY_RESULT_BACKEND_MAX_RETRIES = 10
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#std:setting-accept_content
CELERY_ACCEPT_CONTENT = ["json"]
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#std:setting-task_serializer
CELERY_TASK_SERIALIZER = "json"
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#std:setting-result_serializer
CELERY_RESULT_SERIALIZER = "json"
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#task-time-limit
CELERY_TASK_TIME_LIMIT = 5 * 60
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#task-soft-time-limit
CELERY_TASK_SOFT_TIME_LIMIT = 60
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#beat-scheduler
CELERY_BEAT_SCHEDULER = "django_celery_beat.schedulers:DatabaseScheduler"
# The DatabaseScheduler still syncs this static schedule into the beat tables on
# startup, so an entry here is all a periodic job needs.
#
# Every 10 minutes against a 30-minute window: a reminder has to go out before
# the slot, and a cadence equal to the window would miss anything booked just
# after a sweep. Running it three times per window costs two no-op passes —
# `send_due_reminders` skips an appointment that already has a reminder
# notification, so a second pass sends nothing rather than buzzing twice.
CELERY_BEAT_SCHEDULE = {
    "send-appointment-reminders": {
        "task": "docatho_backend.healthcare.tasks.send_appointment_reminders",
        "schedule": 10 * 60,
    },
}
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#worker-send-task-events
CELERY_WORKER_SEND_TASK_EVENTS = True
# https://docs.celeryq.dev/en/stable/userguide/configuration.html#std-setting-task_send_sent_event
CELERY_TASK_SEND_SENT_EVENT = True
