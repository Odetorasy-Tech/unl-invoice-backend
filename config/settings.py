"""
Django settings for the Uniterm Invoice API.

Every value that differs between environments comes from environment
variables (see .env.example). Nothing secret is hard-coded here.
"""
import os
from pathlib import Path
from urllib.parse import unquote, urlparse

BASE_DIR = Path(__file__).resolve().parent.parent

try:  # optional: load a local .env when running outside a container
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / ".env")
except ImportError:  # pragma: no cover
    pass


def env(name, default=None, required=False):
    value = os.environ.get(name, default)
    if required and not value:
        raise RuntimeError(f"Environment variable {name} must be set")
    return value


def env_bool(name, default=False):
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def env_list(name, default=""):
    return [v.strip() for v in os.environ.get(name, default).split(",") if v.strip()]


SECRET_KEY = env("DJANGO_SECRET_KEY", required=True)
DEBUG = env_bool("DJANGO_DEBUG", False)
ALLOWED_HOSTS = env_list("ALLOWED_HOSTS", "*")

INSTALLED_APPS = [
    # contenttypes/auth are installed only so DRF's imports work. Their
    # tables are never used: app users live in the existing `users` table.
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "corsheaders",
    "rest_framework",
    "api",
]

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
    "api.lib.middleware.ClearStaleSessionCookieMiddleware",
    # long requests sent as jobs answer at once; the copy that does the work goes through the
    # audit log and everything after it
    "api.lib.middleware.BackgroundJobMiddleware",
    "api.lib.audit.AuditLogMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
APPEND_SLASH = False


def _database_from_url(url):
    p = urlparse(url)
    options = {}
    for pair in (p.query or "").split("&"):
        if "=" in pair:
            k, v = pair.split("=", 1)
            options[k] = unquote(v)
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": unquote(p.path.lstrip("/")),
        "USER": unquote(p.username or ""),
        "PASSWORD": unquote(p.password or ""),
        "HOST": p.hostname or "",
        "PORT": str(p.port or 5432),
        "OPTIONS": options,
        "CONN_MAX_AGE": int(env("DB_CONN_MAX_AGE", "60")),
        "CONN_HEALTH_CHECKS": True,
    }


def _database_from_parts():
    """On ECS the credentials come from Secrets Manager as separate values."""
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env("DB_NAME", "uniterm"),
        "USER": env("DB_USER", required=True),
        "PASSWORD": env("DB_PASSWORD", required=True),
        "HOST": env("DB_HOST", required=True),
        "PORT": env("DB_PORT", "5432"),
        "OPTIONS": {"sslmode": env("DB_SSLMODE", "require")},
        "CONN_MAX_AGE": int(env("DB_CONN_MAX_AGE", "60")),
        "CONN_HEALTH_CHECKS": True,
    }


DATABASES = {
    "default": _database_from_url(os.environ["DATABASE_URL"])
    if os.environ.get("DATABASE_URL")
    else _database_from_parts()
}

# Every existing table is unmanaged (managed = False on the models), so
# Django never alters them. New tables are normal Django models created by
# `python manage.py migrate` (api/migrations).
DEFAULT_AUTO_FIELD = "django.db.models.AutoField"

USE_TZ = True
# Dates ("today", sent dates, due dates, report names) follow the office's time zone.
# Stored times stay in UTC (USE_TZ).
TIME_ZONE = env("TIME_ZONE", "Africa/Lagos")
USE_I18N = False

REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": [
        "api.lib.parsers.ObjectJSONParser",  # JSON, and the body must be one object
    ],
    "DEFAULT_AUTHENTICATION_CLASSES": ["api.lib.authentication.SessionTokenAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["api.lib.permissions.RoleAccess"],
    "EXCEPTION_HANDLER": "api.lib.errors.exception_handler",
    "UNAUTHENTICATED_USER": None,
    # "?format=xlsx" is ours (the Excel downloads read it); DRF must not treat it as a renderer
    # choice, or every Excel download fails with a not-found error.
    "URL_FORMAT_OVERRIDE": None,
}

# ---- CORS (same rule as the Express app: one frontend origin, cookies on)
CORS_ALLOWED_ORIGINS = env_list("FRONTEND_URL")
CORS_ALLOW_CREDENTIALS = True
# extra addresses allowed to send changes with the login cookie (besides FRONTEND_URL)
CSRF_EXTRA_ORIGINS = env_list("CSRF_EXTRA_ORIGINS", "")

# ---- Auth
AUTH_SECRET = env("AUTH_SECRET", required=True)  # signs 5-minute MFA challenges
SESSION_COOKIE_NAME_APP = "sid"
SESSION_TTL_DAYS = int(env("SESSION_TTL_DAYS", "30"))  # longest a login lasts
SESSION_IDLE_HOURS = int(env("SESSION_IDLE_HOURS", "12"))  # ends after this long without use
COOKIE_SAME_SITE = env("COOKIE_SAME_SITE", "lax").capitalize()  # Lax / None / Strict
TOTP_ISSUER = env("TOTP_ISSUER", "Uniterm Invoice")

# ---- Storage (S3)
AWS_REGION = env("AWS_REGION", "af-south-1")
S3_BUCKET = env("AWS_FILES_BUCKET", required=True)
S3_PRIVATE_PREFIX = "private-documents/"
MAX_UPLOAD_MB = int(env("MAX_UPLOAD_MB", "25"))  # largest file a user may upload
# Client emails carry the PDF the app drew in the browser (same as Download). Set to false only
# to let older app versions send with the server's own drawing.
REQUIRE_BROWSER_PDF = env_bool("REQUIRE_BROWSER_PDF", True)
S3_PUBLIC_PREFIX = "public-assets/"
# Public base URL of this API, used to build links to public assets
# (signatures, profile images), e.g. https://api.example.com
PUBLIC_API_BASE_URL = env("PUBLIC_API_BASE_URL", "").rstrip("/")

# ---- Email
EMAIL_BACKEND_KIND = env("EMAIL_BACKEND", "smtp")  # smtp | ses | console
EMAIL_HOST = env("EMAIL_HOST", "smtp.bizmail.yahoo.com")
EMAIL_PORT = int(env("EMAIL_PORT", "465"))
EMAIL_HOST_USER = env("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_SSL = env_bool("EMAIL_USE_SSL", EMAIL_PORT == 465)
EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", EMAIL_PORT == 587)
EMAIL_TIMEOUT = 30
EMAIL_FROM = env("EMAIL_FROM", EMAIL_HOST_USER)  # e.g. "Uniterm Accounts <accounts@uniterm.com>"
SES_REGION = env("SES_REGION", AWS_REGION)

# ---- Microsoft 365 (optional second provider; choose in Settings -> Email)
# a) SMTP with mailbox password (works until Microsoft removes it; the M365
#    admin must allow "Authenticated SMTP" for this mailbox):
MS_SMTP_HOST = env("MS_SMTP_HOST", "smtp.office365.com")
MS_SMTP_PORT = int(env("MS_SMTP_PORT", "587"))
MS_SMTP_USER = env("MS_SMTP_USER", "")
MS_SMTP_PASSWORD = env("MS_SMTP_PASSWORD", "")
# b) Microsoft Graph with an app registration (OAuth, the long-term way):
MS_TENANT_ID = env("MS_TENANT_ID", "")
MS_CLIENT_ID = env("MS_CLIENT_ID", "")
MS_CLIENT_SECRET = env("MS_CLIENT_SECRET", "")

# ---- Push notifications (api/lib/push.py). Optional: without these the app makes its own
# key pair once and keeps it encrypted in the database.
VAPID_PUBLIC_KEY = env("VAPID_PUBLIC_KEY", "")
VAPID_PRIVATE_KEY = env("VAPID_PRIVATE_KEY", "")
VAPID_SUBJECT = env("VAPID_SUBJECT", "")  # mailto:you@company.com or https://your-app
MS_SENDER = env("MS_SENDER", "")  # mailbox that sends, e.g. accounts@uniterm.com
# From header for both Microsoft options, e.g. "Uniterm Accounts <accounts@uniterm.com>"
MS_FROM = env("MS_FROM", MS_SENDER or MS_SMTP_USER)
# Emails over ~2.8 MB of attachments need Mail.ReadWrite (drafts). Off by default:
# Mail.Send alone cannot do it, so those go through the backup provider.
MS_GRAPH_LARGE_FILES = env("MS_GRAPH_LARGE_FILES", "false").lower() in ("1", "true", "yes")
# c) "Connect my Outlook": one person signs in; the app sends only as them.
#    Uses MS_TENANT_ID / MS_CLIENT_ID / MS_CLIENT_SECRET from the app registration.
#    Must match the Redirect URI in the app registration exactly.
MS_REDIRECT_URI = env(
    "MS_REDIRECT_URI",
    (env_list("FRONTEND_URL") or [""])[0].rstrip("/") + "/api/email/microsoft/callback",
)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": env("LOG_LEVEL", "INFO").upper()},
}

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
