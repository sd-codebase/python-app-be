"""Login OTP by SMS through Fast2SMS (DLT route), sent next to the WhatsApp OTP.

Everything is in the app's database (admin dashboard > App settings), nothing in .env:
  sms_otp                     on/off flag: who gets the SMS (targeting works as for any flag)
  server_fast2sms_api_key     text: Fast2SMS API key
  server_fast2sms_sender_id   text: DLT sender id (TSTEXA)
  server_fast2sms_message_id  text: Fast2SMS DLT message id of the template (240265)
server_* settings are never sent to the apps (see utils/feature_flags.server_only).

DLT template: "{#var#} is your OTP for {#var#}. Valid for {#var#}. For help, contact {#var#}. - TESTEXA Labs"
The four values are the ones the WhatsApp template uses: OTP, app name, "10 Minutes", contact number.

API (docs.fast2sms.com/reference/dlt-sms): GET https://www.fast2sms.com/dev/bulkV2, key in the
`Authorization` header, success = HTTP 200 with {"return": true, "request_id": ..., "message": [...]}.
The key is never logged.
"""
from typing import Dict

import httpx

from app.config import settings

FAST2SMS_URL = "https://www.fast2sms.com/dev/bulkV2"
TIMEOUT_SECONDS = 15
SETTING_KEYS = {
    "api_key": "server_fast2sms_api_key",
    "sender_id": "server_fast2sms_sender_id",
    "message_id": "server_fast2sms_message_id",
}


def ten_digits(phone: str) -> str:
    """'919876543210' or '+91 98765 43210' -> '9876543210'."""
    digits = "".join(ch for ch in str(phone) if ch.isdigit())
    return digits[-10:]


async def load_sms_config(db) -> Dict[str, str]:
    """The three Fast2SMS values from the database; a missing one comes back as ''."""
    from app.routes.feature_flags import get_setting
    return {name: str(await get_setting(db, key, "") or "").strip() for name, key in SETTING_KEYS.items()}


async def send_sms_otp(phone: str, otp: str, config: Dict[str, str]) -> bool:
    """Send the login OTP by SMS. Returns True only when Fast2SMS accepted it. Never raises."""
    number = ten_digits(phone)
    if settings.notification_mode == "development":
        print(f"[SMS] Development mode - SMS would be sent to: {number}, OTP: {otp}")
        return True
    missing = [SETTING_KEYS[k] for k in SETTING_KEYS if not config.get(k)]
    if missing:
        print(f"[SMS] Not sent: setting(s) missing in the database: {', '.join(missing)}")
        return False
    params = {
        "route": "dlt",
        "sender_id": config["sender_id"],
        "message": config["message_id"],
        "variables_values": "|".join([otp, settings.whatsapp_app_name, "10 Minutes", settings.whatsapp_contact_number]),
        "numbers": number,
    }
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                FAST2SMS_URL, params=params,
                headers={"Authorization": config["api_key"]}, timeout=TIMEOUT_SECONDS,
            )
    except httpx.HTTPError as e:
        print(f"[SMS] Failed to send OTP to {number}: {type(e).__name__} {e}")
        return False
    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.status_code == 200 and body.get("return") is True:
        print(f"[SMS] OTP sent to {number} (request {body.get('request_id')})")
        return True
    print(f"[SMS] Failed to send OTP to {number}: {response.status_code} {str(body or response.text)[:200]}")
    return False
