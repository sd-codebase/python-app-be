"""Server-side checks of payments with Google Play, the App Store and Razorpay. Credentials come from settings (env);
with none set a provider raises PurchaseError("not_configured") and nothing is credited. Each function returns only what the
credit grant needs, so tests replace these with fakes."""
import base64
import hashlib
import hmac
import time
from typing import Any, Dict

import httpx
from jose import jwt

from app.config import settings
from app.utils.purchases import PurchaseError

TIMEOUT = 20.0


def _need(*values: str, name: str) -> None:
    if not all(values):
        raise PurchaseError("not_configured", f"{name} payments are not set up yet.")


# ---- Google Play ------------------------------------------------------------------------------------------------
async def _google_access_token(client: httpx.AsyncClient) -> str:
    import json

    info = json.load(open(settings.google_play_service_account_json))
    now = int(time.time())
    assertion = jwt.encode({"iss": info["client_email"], "scope": "https://www.googleapis.com/auth/androidpublisher", "aud": info["token_uri"], "iat": now, "exp": now + 3000},
                           info["private_key"], algorithm="RS256")
    r = await client.post(info["token_uri"], data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion})
    r.raise_for_status()
    return r.json()["access_token"]


async def verify_google(product_id: str, purchase_token: str) -> Dict[str, Any]:
    """Returns {txn_id (the Google order id)}. The purchase must be in the purchased state for THIS app's package."""
    _need(settings.google_play_package, settings.google_play_service_account_json, name="Google Play")
    base = f"https://androidpublisher.googleapis.com/androidpublisher/v3/applications/{settings.google_play_package}/purchases/products/{product_id}/tokens/{purchase_token}"
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        h = {"Authorization": "Bearer " + await _google_access_token(c)}
        r = await c.get(base, headers=h)
        if r.status_code in (400, 404):
            raise PurchaseError("invalid_purchase", "This purchase could not be verified.")
        r.raise_for_status()
        d = r.json()
        if d.get("purchaseState") != 0 or not d.get("orderId"):
            raise PurchaseError("not_paid", "This purchase is not completed (cancelled or pending).")
    return {"txn_id": d["orderId"]}


async def consume_google(product_id: str, purchase_token: str) -> None:
    """Credits are consumable: after granting, consume the purchase so the pack can be bought again. Best effort; a failure is retried by the app."""
    base = f"https://androidpublisher.googleapis.com/androidpublisher/v3/applications/{settings.google_play_package}/purchases/products/{product_id}/tokens/{purchase_token}:consume"
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        await c.post(base, headers={"Authorization": "Bearer " + await _google_access_token(c)})


# ---- Apple App Store --------------------------------------------------------------------------------------------
def _apple_jwt() -> str:
    now = int(time.time())
    key = open(settings.apple_private_key_path).read()
    return jwt.encode({"iss": settings.apple_issuer_id, "iat": now, "exp": now + 1500, "aud": "appstoreconnect-v1", "bid": settings.apple_bundle_id},
                      key, algorithm="ES256", headers={"kid": settings.apple_key_id})


async def verify_apple(product_id: str, transaction_id: str) -> Dict[str, Any]:
    """Looks the transaction up on Apple's own server (over TLS), so what comes back is Apple's word; we then check it is for this app and this product."""
    _need(settings.apple_bundle_id, settings.apple_issuer_id, settings.apple_key_id, settings.apple_private_key_path, name="App Store")
    host = "api.storekit-sandbox.itunes.apple.com" if settings.apple_environment == "sandbox" else "api.storekit.itunes.apple.com"
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.get(f"https://{host}/inApps/v1/transactions/{transaction_id}", headers={"Authorization": "Bearer " + _apple_jwt()})
    if r.status_code in (400, 404):
        raise PurchaseError("invalid_purchase", "This purchase could not be verified.")
    r.raise_for_status()
    t = jwt.get_unverified_claims(r.json()["signedTransactionInfo"])
    if t.get("bundleId") != settings.apple_bundle_id or t.get("productId") != product_id or t.get("revocationDate"):
        raise PurchaseError("invalid_purchase", "This purchase does not match this app.")
    return {"txn_id": str(t["transactionId"])}


# ---- Razorpay (web) ---------------------------------------------------------------------------------------------
async def create_razorpay_order(amount_rupees: int, receipt: str, notes: Dict[str, str]) -> Dict[str, Any]:
    _need(settings.razorpay_key_id, settings.razorpay_key_secret, name="Online")
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.post("https://api.razorpay.com/v1/orders", auth=(settings.razorpay_key_id, settings.razorpay_key_secret),
                         json={"amount": amount_rupees * 100, "currency": "INR", "receipt": receipt, "notes": notes})
    r.raise_for_status()
    d = r.json()
    return {"order_id": d["id"], "amount": d["amount"], "currency": d["currency"], "key_id": settings.razorpay_key_id}


def razorpay_signature_ok(raw_body: bytes, signature: str) -> bool:
    if not settings.razorpay_webhook_secret or not signature:
        return False
    expected = hmac.new(settings.razorpay_webhook_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)
