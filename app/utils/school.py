"""The school apps (Std 4, Std 7, Std 1-8). Everything gated on this leaves the other apps unchanged."""
from app.config import settings

SCHOOL_DATABASES = ("scholarship-4", "scholarship-7", "school-1-8")


def is_school() -> bool:
    return settings.database_name in SCHOOL_DATABASES


def is_multi_user() -> bool:
    """Std 1-8 only: up to 3 users per account. Checked by database name, which is the same on local and prod
    (APP_FOR differs: "school18" locally, "school-1-8" on the server)."""
    return settings.database_name == "school-1-8"
