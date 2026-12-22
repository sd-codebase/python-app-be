from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # Environment
    environment: str = "development"

    # Database
    mongodb_url: str = "mongodb://localhost:27017"
    database_name: str = "education_db"

    # Shared messages end with <share_link_base>/<app>, the website page that opens the right store
    share_link_base: str = "https://entrancemocktest.in/get"

    # Migration
    app_for: str = "jee-mains"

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

    # Serve chapter/subject/full-mock tests from the pre-built pool (collection test_pool).
    # Set TEST_POOL_ENABLED=false in .env and restart to go back to on-the-spot selection, no code deploy needed.
    test_pool_enabled: bool = True

    # Admin-triggered AI insights for the performance dashboard (admin-ui-api branch only). Key stays in .env, never in code.
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"

    # Test Settings
    test_num_questions: int = 30
    test_negative_marking: bool = True
    test_negative_marks: float = 0.25
    test_correct_marks: float = 1.0

    class Config:
        env_file = ".env"


settings = Settings()
