"""Server-side checks of payments with Google Play, the App Store, PhonePe and Razorpay. Credentials come from settings (env);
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


async def google_voided(start_ms: int, page_token: str = "") -> Dict[str, Any]:
    """One page of voided one-time purchases (refunds, chargebacks, cancellations) since start_ms (Google keeps 30 days).
    Returns {items: [{purchaseToken, orderId, voidedTimeMillis, ...}], next: page token or ""}."""
    _need(settings.google_play_package, settings.google_play_service_account_json, name="Google Play")
    url = f"https://androidpublisher.googleapis.com/androidpublisher/v3/applications/{settings.google_play_package}/purchases/voidedpurchases"
    params = {"startTime": str(start_ms), "maxResults": "1000"}
    if page_token:
        params["token"] = page_token
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.get(url, params=params, headers={"Authorization": "Bearer " + await _google_access_token(c)})
    r.raise_for_status()
    d = r.json()
    return {"items": d.get("voidedPurchases") or [], "next": (d.get("tokenPagination") or {}).get("nextPageToken") or ""}


async def google_purchase(product_id: str, purchase_token: str) -> Dict[str, Any]:
    """Google's current record of one one-time purchase: {purchaseState (0 paid, 1 cancelled/refunded, 2 pending), orderId, ...};
    {} when Google does not know the token."""
    _need(settings.google_play_package, settings.google_play_service_account_json, name="Google Play")
    base = f"https://androidpublisher.googleapis.com/androidpublisher/v3/applications/{settings.google_play_package}/purchases/products/{product_id}/tokens/{purchase_token}"
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.get(base, headers={"Authorization": "Bearer " + await _google_access_token(c)})
    if r.status_code in (400, 404, 410):
        return {}
    r.raise_for_status()
    return r.json()


async def refund_google(order_id: str) -> None:
    """Refund a Play order and revoke the item (orders.refund, revoke=true). Needs the service account's Play permission
    'Manage orders and subscriptions'. Raises PurchaseError("refund_refused") with Google's message when Google says no."""
    _need(settings.google_play_package, settings.google_play_service_account_json, name="Google Play")
    url = f"https://androidpublisher.googleapis.com/androidpublisher/v3/applications/{settings.google_play_package}/orders/{order_id}:refund"
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.post(url, params={"revoke": "true"}, headers={"Authorization": "Bearer " + await _google_access_token(c)})
    if 400 <= r.status_code < 500:
        try:
            msg = r.json().get("error", {}).get("message") or r.text
        except Exception:
            msg = r.text
        raise PurchaseError("refund_refused", f"Google: {str(msg)[:250]}")
    r.raise_for_status()


GOOGLE_CERTS_URL = "https://www.googleapis.com/oauth2/v3/certs"
_certs: Dict[str, Any] = {"at": 0.0, "keys": None}


async def _google_certs() -> Dict[str, Any]:
    if not _certs["keys"] or time.time() - _certs["at"] > 3600:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            r = await c.get(GOOGLE_CERTS_URL)
        r.raise_for_status()
        _certs.update(at=time.time(), keys=r.json())
    return _certs["keys"]


async def verify_pubsub_push(authorization: str) -> Dict[str, Any]:
    """A Pub/Sub push carries 'Authorization: Bearer <Google-signed OIDC token>'. Accept it only if Google signed it, it is for our
    push URL (audience) and was made for our push service account. Raises PurchaseError("not_configured" | "unauthorized")."""
    _need(settings.google_rtdn_audience, settings.google_rtdn_push_email, name="Play notifications")
    if not authorization.startswith("Bearer "):
        raise PurchaseError("unauthorized", "missing token")
    keys = await _google_certs()  # network trouble here propagates: the endpoint answers 503 and Pub/Sub retries
    try:
        claims = jwt.decode(authorization[7:], keys, algorithms=["RS256"], audience=settings.google_rtdn_audience,
                            options={"verify_at_hash": False})
    except Exception as e:
        raise PurchaseError("unauthorized", f"bad token: {type(e).__name__}")
    if claims.get("iss") not in ("https://accounts.google.com", "accounts.google.com"):
        raise PurchaseError("unauthorized", "wrong issuer")
    if claims.get("email") != settings.google_rtdn_push_email or not claims.get("email_verified"):
        raise PurchaseError("unauthorized", "wrong sender")
    return claims


# ---- Apple App Store --------------------------------------------------------------------------------------------
def _apple_jwt() -> str:
    now = int(time.time())
    key = open(settings.apple_private_key_path).read()
    return jwt.encode({"iss": settings.apple_issuer_id, "iat": now, "exp": now + 1500, "aud": "appstoreconnect-v1", "bid": settings.apple_bundle_id},
                      key, algorithm="ES256", headers={"kid": settings.apple_key_id})


APPLE_HOSTS = {"production": "api.storekit.itunes.apple.com", "sandbox": "api.storekit-sandbox.itunes.apple.com"}


async def apple_transaction(transaction_id: str) -> Dict[str, Any]:
    """Apple's own record of one transaction (App Store Server API, over TLS, so it is Apple's word): the decoded claims
    plus "environment". Asks the configured environment first; a production server then also asks the sandbox (App Review
    and TestFlight purchases live there), as Apple advises. Raises PurchaseError(invalid_purchase) when neither knows it."""
    _need(settings.apple_bundle_id, settings.apple_issuer_id, settings.apple_key_id, settings.apple_private_key_path, name="App Store")
    if not str(transaction_id or "").isdigit():
        raise PurchaseError("invalid_purchase", "This purchase could not be verified.")
    order = ["sandbox"] if settings.apple_environment == "sandbox" else ["production"] + (["sandbox"] if settings.apple_accept_sandbox else [])
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        for env in order:
            r = await c.get(f"https://{APPLE_HOSTS[env]}/inApps/v1/transactions/{transaction_id}", headers={"Authorization": "Bearer " + _apple_jwt()})
            if r.status_code in (400, 404):
                continue
            r.raise_for_status()
            t = jwt.get_unverified_claims(r.json()["signedTransactionInfo"])
            return {**t, "environment": env}
    raise PurchaseError("invalid_purchase", "This purchase could not be verified.")


async def verify_apple(product_id: str, transaction_id: str) -> Dict[str, Any]:
    """Looks the transaction up on Apple's own server (over TLS), so what comes back is Apple's word; we then check it is for this app and this product."""
    t = await apple_transaction(transaction_id)
    if t.get("bundleId") != settings.apple_bundle_id or t.get("productId") != product_id or t.get("revocationDate"):
        raise PurchaseError("invalid_purchase", "This purchase does not match this app.")
    return {"txn_id": str(t["transactionId"])}


async def verify_apple_pro(product_id: str, transaction_id: str, account_token: str) -> Dict[str, Any]:
    """A Pro purchase on iPhone: Apple's record must be this app, this product, not refunded, and (when the app set one)
    bought with this account's appAccountToken, so a purchase made while signed in to another account is refused.
    Returns {txn_id, environment}."""
    t = await apple_transaction(transaction_id)
    if t.get("bundleId") != settings.apple_bundle_id or t.get("productId") != product_id:
        raise PurchaseError("invalid_purchase", "This purchase does not match this app.")
    if t.get("revocationDate"):
        raise PurchaseError("not_paid", "This purchase was refunded or cancelled.")
    token = str(t.get("appAccountToken") or "").lower()
    if token and token != account_token.lower():
        raise PurchaseError("invalid_purchase", "This purchase belongs to a different account.")
    return {"txn_id": str(t["transactionId"]), "environment": t["environment"]}


# ---- PhonePe (web) ---------------------------------------------------------------------------------------------
_pp_token: Dict[str, Any] = {"value": None, "expires": 0}


def _pp_hosts() -> Dict[str, str]:
    if settings.phonepe_environment == "production":
        return {"token": "https://api.phonepe.com/apis/identity-manager/v1/oauth/token", "base": "https://api.phonepe.com/apis/pg/checkout/v2"}
    return {"token": "https://api-preprod.phonepe.com/apis/pg-sandbox/v1/oauth/token", "base": "https://api-preprod.phonepe.com/apis/pg-sandbox/checkout/v2"}


async def _phonepe_auth(c: httpx.AsyncClient) -> Dict[str, str]:
    """O-Bearer token from PhonePe, reused until 5 minutes before it expires."""
    _need(settings.phonepe_client_id, settings.phonepe_client_secret, name="Online")
    if not _pp_token["value"] or time.time() > _pp_token["expires"] - 300:
        r = await c.post(_pp_hosts()["token"], data={"client_id": settings.phonepe_client_id, "client_version": settings.phonepe_client_version,
                                                      "client_secret": settings.phonepe_client_secret, "grant_type": "client_credentials"})
        r.raise_for_status()
        d = r.json()
        _pp_token.update(value=d["access_token"], expires=float(d.get("expires_at") or time.time() + 600))
    return {"Authorization": "O-Bearer " + _pp_token["value"], "Content-Type": "application/json"}


async def create_phonepe_order(amount_rupees: int, merchant_order_id: str, redirect_url: str) -> Dict[str, Any]:
    """Starts a checkout. The amount (in paise) is set here from the pack, never by the browser."""
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.post(_pp_hosts()["base"] + "/pay", headers=await _phonepe_auth(c), json={
            "merchantOrderId": merchant_order_id, "amount": amount_rupees * 100, "expireAfter": 1800,
            "paymentFlow": {"type": "PG_CHECKOUT", "merchantUrls": {"redirectUrl": redirect_url}}})
    if r.status_code >= 400:
        raise PurchaseError("order_failed", "Could not start the payment. Please try again.")
    d = r.json()
    return {"redirect_url": d["redirectUrl"], "order_id": d.get("orderId")}


async def phonepe_order_status(merchant_order_id: str) -> Dict[str, Any]:
    """Asks PhonePe directly (not the browser, not the webhook body) what happened: {state: PENDING|COMPLETED|FAILED, amount (paise)}."""
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.get(f"{_pp_hosts()['base']}/order/{merchant_order_id}/status", headers=await _phonepe_auth(c))
    if r.status_code == 404 or (r.status_code == 400 and "INVALID_MERCHANT_ORDER_ID" in r.text):
        raise PurchaseError("invalid_purchase", "This payment was not found.")
    r.raise_for_status()
    d = r.json()
    return {"state": d.get("state"), "amount": d.get("amount")}


def phonepe_webhook_ok(authorization: str) -> bool:
    """PhonePe sends SHA256("username:password") in the Authorization header (the pair is set in its dashboard)."""
    if not settings.phonepe_webhook_username or not settings.phonepe_webhook_password or not authorization:
        return False
    expected = hashlib.sha256(f"{settings.phonepe_webhook_username}:{settings.phonepe_webhook_password}".encode()).hexdigest()
    got = authorization.strip().split(" ")[-1].lower()
    return hmac.compare_digest(expected, got)


# ---- Razorpay (web) ---------------------------------------------------------------------------------------------
async def create_razorpay_order(amount_rupees: int, receipt: str) -> Dict[str, Any]:
    _need(settings.razorpay_key_id, settings.razorpay_key_secret, name="Online")
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.post("https://api.razorpay.com/v1/orders", auth=(settings.razorpay_key_id, settings.razorpay_key_secret),
                         json={"amount": amount_rupees * 100, "currency": "INR", "receipt": receipt})
    if r.status_code >= 400:
        raise PurchaseError("order_failed", "Could not start the payment. Please try again.")
    d = r.json()
    return {"razorpay_order_id": d["id"], "amount": d["amount"], "currency": d["currency"], "key_id": settings.razorpay_key_id}


async def refund_razorpay(payment_id: str, amount_rupees: int) -> Dict[str, Any]:
    """Full refund of a captured Razorpay payment. Raises PurchaseError("refund_refused") with Razorpay's message."""
    _need(settings.razorpay_key_id, settings.razorpay_key_secret, name="Online")
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.post(f"https://api.razorpay.com/v1/payments/{payment_id}/refund", auth=(settings.razorpay_key_id, settings.razorpay_key_secret),
                         json={"amount": int(amount_rupees) * 100})
    if 400 <= r.status_code < 500:
        try:
            msg = r.json().get("error", {}).get("description") or r.text
        except Exception:
            msg = r.text
        raise PurchaseError("refund_refused", f"Razorpay: {str(msg)[:250]}")
    r.raise_for_status()
    return {"refund_id": r.json().get("id")}


def razorpay_checkout_signature_ok(order_id: str, payment_id: str, signature: str) -> bool:
    """What the Razorpay checkout window returns: HMAC-SHA256 of 'order_id|payment_id' with our key secret."""
    if not settings.razorpay_key_secret or not signature:
        return False
    expected = hmac.new(settings.razorpay_key_secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def razorpay_webhook_ok(raw_body: bytes, signature: str) -> bool:
    if not settings.razorpay_webhook_secret or not signature:
        return False
    return hmac.compare_digest(hmac.new(settings.razorpay_webhook_secret.encode(), raw_body, hashlib.sha256).hexdigest(), signature)


async def razorpay_payment(payment_id: str) -> Dict[str, Any]:
    """Asks Razorpay directly about a payment: {status, order_id, amount (paise), currency}."""
    _need(settings.razorpay_key_id, settings.razorpay_key_secret, name="Online")
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.get(f"https://api.razorpay.com/v1/payments/{payment_id}", auth=(settings.razorpay_key_id, settings.razorpay_key_secret))
    if r.status_code in (400, 404):
        raise PurchaseError("invalid_purchase", "This payment was not found.")
    r.raise_for_status()
    d = r.json()
    return {"status": d.get("status"), "order_id": d.get("order_id"), "amount": d.get("amount"), "currency": d.get("currency")}
