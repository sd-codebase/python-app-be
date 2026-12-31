"""Settings of the admin app. Read from .env.admin.local, never from the student backends' .env."""
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class AdminSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env.admin.local", extra="ignore")

    admin_mongodb_url: str
    admin_jwt_secret: str
    admin_mongodb_edit_url: str = ""
    admin_database_name: str = "admin_panel"
    # the partners portal database, on the editing connection (admin_mongodb_edit_url)
    admin_partners_database_name: str = "partners"
    admin_allowed_origins: str = "http://localhost:3051"

    notification_mode: str = "development"
    whatsapp_api_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_contact_number: str = ""
    whatsapp_template_name: str = ""
    whatsapp_template_language: str = "en_US"
    whatsapp_app_name: str = "Admin Panel"


settings = AdminSettings()
SNAPSHOT_DIR = ROOT / ".admin-snapshots"


def _share_with_sender() -> None:
    # send_whatsapp_otp reads the student app's settings object; give it the admin values
    from app.config import settings as base

    for name in ("notification_mode", "whatsapp_api_token", "whatsapp_phone_number_id", "whatsapp_contact_number",
                 "whatsapp_template_name", "whatsapp_template_language", "whatsapp_app_name"):
        setattr(base, name, getattr(settings, name))


_share_with_sender()
