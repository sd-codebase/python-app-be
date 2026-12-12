import os

from pydantic_settings import BaseSettings

from app.tenant import current_app_id, current_app_id_or_none

# Settings each app may override with APP_<APP_ID>_<NAME>, e.g. APP_NEET_JWT_SECRET_KEY
PER_APP = {
    "jwt_secret_key", "whatsapp_api_token", "whatsapp_phone_number_id", "whatsapp_app_name",
    "whatsapp_contact_number", "whatsapp_template_name", "whatsapp_template_language",
    "demo_whatsapp_number", "demo_otp",
}


class Settings(BaseSettings):
    # Environment
    environment: str = "development"

    # Database
    database_url: str = "postgresql://api@localhost:5433/emt"
    # browser addresses allowed to call the API from another origin (the admin panel)
    cors_origins: str = "http://localhost:3000,http://localhost:3050"

    # JWT Settings
    jwt_secret_key: str = "your-secret-key-change-in-production"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 144000  # 100 days

    # OTP Settings
    otp_expire_minutes: int = 10

    # Gmail SMTP Settings
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from_email: str = ""
    smtp_from_name: str = "MockTest"

    # WhatsApp API Settings (loaded from .env)
    whatsapp_api_token: str = ""
    whatsapp_phone_number_id: str = ""
    notification_mode: str = "development"
    whatsapp_app_name: str = ""
    whatsapp_contact_number: str = ""
    whatsapp_template_name: str = ""
    whatsapp_template_language: str = ""

    # Demo Login Account
    demo_whatsapp_number: str = ""
    demo_otp: str = ""

    # Test Settings
    test_num_questions: int = 30
    test_negative_marking: bool = True
    test_negative_marks: float = 0.25
    test_correct_marks: float = 1.0

    class Config:
        env_file = ".env"
        extra = "ignore"

    @property
    def database_name(self) -> str:
        """Each app used to have its own database, and some rules are keyed by that name."""
        return current_app_id()

    def __getattribute__(self, name):
        if name in PER_APP:
            app_id = current_app_id_or_none()
            if app_id:
                value = os.environ.get(f"APP_{app_id}_{name}".upper().replace("-", "_"))
                if value is not None:
                    return value
        return super().__getattribute__(name)


settings = Settings()
