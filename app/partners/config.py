"""Settings of the partners service. Read from .env.partners.local, never from the app backends' .env."""
from pathlib import Path
from typing import Dict

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class PartnersSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env.partners.local", extra="ignore")

    partners_mongodb_url: str = "mongodb://localhost:27017"
    partners_database_name: str = "partners"
    partners_jwt_secret: str = ""
    partners_internal_key: str = ""
    partners_allowed_origins: str = "https://partners.entrancemocktest.in"
    partners_session_days: int = 30

    # {app_for: {"url": "http://127.0.0.1:8051", "portal_key": "..."}}  (JSON in the env file)
    app_backends: Dict[str, Dict[str, str]] = {}

    notification_mode: str = "development"
    whatsapp_api_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_contact_number: str = ""
    whatsapp_template_name: str = ""
    whatsapp_template_language: str = "en_US"
    whatsapp_app_name: str = "Partners"


settings = PartnersSettings()


def _share_with_sender() -> None:
    # send_whatsapp_otp reads the app backend's settings object; give it the partners values
    from app.config import settings as base

    for name in ("notification_mode", "whatsapp_api_token", "whatsapp_phone_number_id", "whatsapp_contact_number",
                 "whatsapp_template_name", "whatsapp_template_language", "whatsapp_app_name"):
        setattr(base, name, getattr(settings, name))


_share_with_sender()
