"""
Django settings for the Pterodactyl Panel port.

PostgreSQL-first. Configuration is environment-driven and reuses the Laravel
variable names where they still apply; the same APP_KEY the PHP panel used
must be provided so secrets imported from a legacy database (API key tokens,
daemon tokens, TOTP secrets, database passwords) remain readable.
"""

import getpass
import os
from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env(
    DEBUG=(bool, False),
    APP_URL=(str, "http://localhost"),
    DB_HOST=(str, ""),  # empty = local unix socket
    DB_PORT=(int, 5432),
    DB_DATABASE=(str, "panel_dev"),
    DB_USERNAME=(str, getpass.getuser()),
    DB_PASSWORD=(str, ""),
)

if os.path.exists(BASE_DIR / ".env"):
    environ.Env.read_env(BASE_DIR / ".env")

# Laravel APP_KEY ("base64:..." format). Used by the Laravel-compatible
# encrypter for secrets at rest, and as the default Django secret key source.
APP_KEY = env("APP_KEY", default="base64:" + "A" * 43 + "=")
SECRET_KEY = env("DJANGO_SECRET_KEY", default=APP_KEY)

DEBUG = env("DEBUG")
APP_URL = env("APP_URL")

ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=["*"] if DEBUG else [])

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.sessions",
    "rest_framework",
    "panel.core",
    "panel.api",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
]

ROOT_URLCONF = "panel.urls"
WSGI_APPLICATION = "panel.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": []},
    },
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": env("DB_HOST"),
        "PORT": env("DB_PORT"),
        "NAME": env("DB_DATABASE"),
        "USER": env("DB_USERNAME"),
        "PASSWORD": env("DB_PASSWORD"),
    }
}

# The legacy MySQL panel database `import_legacy` reads from. Without the
# LEGACY_DB_* variables this is an empty in-memory placeholder (also used by
# the importer's test suite), so the alias always exists.
if env("LEGACY_DB_DATABASE", default=""):
    DATABASES["legacy"] = {
        "ENGINE": "django.db.backends.mysql",
        "HOST": env("LEGACY_DB_HOST", default="127.0.0.1"),
        "PORT": env.int("LEGACY_DB_PORT", default=3306),
        "NAME": env("LEGACY_DB_DATABASE"),
        "USER": env("LEGACY_DB_USERNAME", default="pterodactyl"),
        "PASSWORD": env("LEGACY_DB_PASSWORD", default=""),
        "OPTIONS": {"charset": "utf8mb4"},
    }
else:
    DATABASES["legacy"] = {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
        # Never create this project's schema there: it stands in for a foreign
        # (Laravel-made) database.
        "TEST": {"MIGRATE": False},
    }

AUTH_USER_MODEL = "core.User"

# The legacy database is read-only source data; never put our schema there.
DATABASE_ROUTERS = ["panel.core.db_router.LegacyDatabaseRouter"]

AUTHENTICATION_BACKENDS = [
    "panel.core.auth_backends.EmailOrUsernameBackend",
]

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 8},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "panel.api.authentication.ApiKeyAuthentication",
        "panel.api.authentication.CsrfExemptSessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_PAGINATION_CLASS": "panel.api.pagination.PanelPagination",
    "PAGE_SIZE": 50,
    "DEFAULT_THROTTLE_RATES": {
        "client": "720/minute",
        "account-email": "6/hour",
        "application": "240/minute",
        "admin": "240/minute",
    },
}

SESSION_ENGINE = "django.contrib.sessions.backends.db"
SESSION_COOKIE_NAME = "pterodactyl_session"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"

USE_TZ = True
TIME_ZONE = env("APP_TIMEZONE", default="UTC")

DEFAULT_AUTO_FIELD = "django.db.models.AutoField"

# Mail, reusing the Laravel variable names. MAIL_MAILER=smtp enables SMTP;
# anything else logs to the console (safe default for development).
if env("MAIL_MAILER", default="log") == "smtp":
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    EMAIL_HOST = env("MAIL_HOST", default="localhost")
    EMAIL_PORT = env.int("MAIL_PORT", default=587)
    EMAIL_HOST_USER = env("MAIL_USERNAME", default="")
    EMAIL_HOST_PASSWORD = env("MAIL_PASSWORD", default="")
    EMAIL_USE_TLS = env("MAIL_ENCRYPTION", default="tls") == "tls"
else:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
DEFAULT_FROM_EMAIL = env("MAIL_FROM_ADDRESS", default="no-reply@localhost")
SEND_INSTALL_NOTIFICATION = env.bool("PTERODACTYL_SEND_INSTALL_NOTIFICATION", default=True)

# Uploaded files (user avatars).
MEDIA_ROOT = env("MEDIA_ROOT", default=str(BASE_DIR / "storage" / "media"))
MEDIA_URL = "/media/"

# Backups: the default `wings` driver stores archives on the daemon. Setting
# BACKUP_DRIVER=s3 (plus the AWS_* variables) streams them to S3 instead.
BACKUPS = {
    "driver": env("BACKUP_DRIVER", default="wings"),
    "bucket": env("AWS_BACKUPS_BUCKET", default=""),
    "region": env("AWS_DEFAULT_REGION", default="us-east-1"),
    "endpoint": env("AWS_ENDPOINT", default=""),
    "access_key": env("AWS_ACCESS_KEY_ID", default=""),
    "secret_key": env("AWS_SECRET_ACCESS_KEY", default=""),
    "max_part_size": env.int("BACKUP_MAX_PART_SIZE", default=5 * 1024**3),
    "presigned_url_lifespan": env.int("BACKUP_PRESIGNED_URL_LIFESPAN", default=60),
}
