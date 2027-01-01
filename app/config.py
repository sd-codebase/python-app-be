from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # Environment
    environment: str = "development"

    # Database
    mongodb_url: str = "mongodb://localhost:27017"
    database_name: str = "education_db"

    # Shared messages end with <share_link_base>/<app>, the website page that opens the right store
    share_link_base: str = "https://entrancemocktest.in/get"

    # School apps: self-study pages are served from <selfstudy_base_url>/<page_id>
    selfstudy_base_url: str = "https://selfstudy.entrancemocktest.in"

    # Migration
    app_for: str = "jee-mains"

    # JWT Settings
    jwt_secret_key: str = "your-secret-key-change-in-production"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 144000  # 100 days

    # Payments (all empty until the owner provides them; a store/provider with no credentials refuses purchases)
    google_play_package: str = ""  # Android applicationId of this app
    google_play_service_account_json: str = ""  # path to the service-account key file
    google_rtdn_audience: str = ""  # Play refund notices (Pub/Sub push): the push URL set as the subscription's OIDC audience
    google_rtdn_push_email: str = ""  # the service account Pub/Sub signs those pushes as; both empty = endpoint refuses (503)
    apple_bundle_id: str = ""
    apple_issuer_id: str = ""
    apple_key_id: str = ""
    apple_private_key_path: str = ""  # the .p8 file
    apple_environment: str = "production"  # or "sandbox"
    # Pro on iPhone: App Review and TestFlight buy in Apple's sandbox, so a production server also accepts sandbox purchases
    # (Apple's advice: ask production first, then sandbox). Set false to accept production purchases only.
    apple_accept_sandbox: bool = True
    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""
    razorpay_webhook_secret: str = ""
    phonepe_client_id: str = ""
    phonepe_client_secret: str = ""
    phonepe_client_version: str = "1"
    phonepe_environment: str = "sandbox"  # or "production"
    phonepe_webhook_username: str = ""  # the username/password set for the webhook in the PhonePe dashboard
    phonepe_webhook_password: str = ""
    web_app_url: str = ""  # where PhonePe sends the student back, e.g. https://entrancemocktest.in/neet/

    # Subscriptions (flag `subscriptions`). Partners service (codes, sales): empty URL = every partner code is invalid.
    partners_api_url: str = ""  # e.g. http://127.0.0.1:8071 (calls <url>/internal/codes/check and <url>/internal/sales)
    partners_internal_key: str = ""  # sent as X-Internal-Key
    portal_api_key: str = ""  # the partners service sends it as X-Portal-Key to /api/portal/*; empty = portal API refuses all calls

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

    # QVerify (internal question-verification app, TestFlight only). Empty = the /api/verify routes answer 404.
    # The routes also need feature flag `qverify` enabled in this app's database.
    verify_key: str = ""

    # Test Settings
    test_num_questions: int = 30
    test_negative_marking: bool = True
    test_negative_marks: float = 0.25
    test_correct_marks: float = 1.0

    class Config:
        env_file = ".env"


settings = Settings()
