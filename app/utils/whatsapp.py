import asyncio

import httpx

from app.config import settings


# WhatsApp now and then answers with a temporary fault ("Something went wrong", "Service temporarily
# unavailable"). These work on a second try. Other errors (bad template, number not on WhatsApp) never do.
RETRY_DELAYS = (1.0, 2.0)
TEMPORARY_CODES = {2, 4, 17, 130429, 131000, 131016, 131048, 131056}


def is_temporary(status_code: int, body: dict) -> bool:
    error = (body or {}).get("error") or {}
    return status_code >= 500 or bool(error.get("is_transient")) or error.get("code") in TEMPORARY_CODES


async def send_whatsapp_otp(phone_number: str, otp: str) -> bool:
    """
    Send OTP via WhatsApp Business API.

    In development mode, only logs to console.
    In production mode, sends actual WhatsApp message via Graph API.

    Args:
        phone_number: Full phone number with country code (e.g. "919876543210")
        otp: The OTP code to send

    Returns:
        True if successful, False otherwise
    """
    if settings.notification_mode == "development":
        print(f"\n{'='*50}")
        print(f"[WHATSAPP] Development mode - Message would be sent to: {phone_number}")
        print(f"[WHATSAPP] OTP: {otp}")
        print(f"{'='*50}\n")
        return True

    try:
        url = f"https://graph.facebook.com/v22.0/{settings.whatsapp_phone_number_id}/messages"
        headers = {
            "Authorization": f"Bearer {settings.whatsapp_api_token}",
            "Content-Type": "application/json",
        }
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": phone_number,
            "type": "template",
            "template": {
                "name": settings.whatsapp_template_name,
                "language": {"code": settings.whatsapp_template_language},
                "components": [
                    {
                        "type": "body",
                        "parameters": [
                            {"type": "text", "text": otp},
                            {"type": "text", "text": settings.whatsapp_app_name},
                            {"type": "text", "text": "10 Minutes"},
                            {"type": "text", "text": settings.whatsapp_contact_number},
                        ],
                    },
                    {
                        "type": "button",
                        "sub_type": "url",
                        "index": 0,
                        "parameters": [
                            {"type": "text", "text": otp}
                        ],
                    },
                ],
            },
        }

        for attempt in range(len(RETRY_DELAYS) + 1):
            try:
                async with httpx.AsyncClient() as client:
                    response = await client.post(url, json=payload, headers=headers, timeout=15)
            except httpx.HTTPError as e:
                response, error_text = None, str(e) or type(e).__name__
            else:
                if response.status_code == 200:
                    print(f"[WHATSAPP] OTP sent successfully to {phone_number}")
                    return True
                error_text = f"{response.status_code} {response.text}"
                try:
                    body = response.json()
                except ValueError:
                    body = {}
                if not is_temporary(response.status_code, body):
                    print(f"[WHATSAPP] Failed to send OTP to {phone_number}: {error_text}")
                    return False

            if attempt < len(RETRY_DELAYS):
                print(f"[WHATSAPP] Temporary failure for {phone_number} (try {attempt + 1}), retrying: {error_text[:160]}")
                await asyncio.sleep(RETRY_DELAYS[attempt])
            else:
                print(f"[WHATSAPP] Failed to send OTP to {phone_number} after {attempt + 1} tries: {error_text}")
                return False

    except Exception as e:
        print(f"[WHATSAPP] Failed to send OTP to {phone_number}: {str(e)}")
        return False
