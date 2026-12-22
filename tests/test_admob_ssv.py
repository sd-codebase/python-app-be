import asyncio
import base64

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.utils.admob_ssv import verify_callback


def _signed(private, message: str, key_id="123") -> str:
    sig = private.sign(message.encode(), ec.ECDSA(hashes.SHA256()))
    return f"{message}&signature={base64.urlsafe_b64encode(sig).decode().rstrip('=')}&key_id={key_id}"


def _keys(private, key_id="123"):
    pem = private.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()

    async def get():
        return {key_id: pem}
    return get


def test_valid_signature_returns_params():
    private = ec.generate_private_key(ec.SECP256R1())
    msg = "ad_network=1&ad_unit=2&reward_amount=5&timestamp=1&transaction_id=abc&user_id=u1&custom_data=nonce-1"
    out = asyncio.run(verify_callback(_signed(private, msg), _keys(private)))
    assert out and out["transaction_id"] == "abc" and out["user_id"] == "u1" and out["custom_data"] == "nonce-1"


def test_tampered_message_or_wrong_key_is_rejected():
    private = ec.generate_private_key(ec.SECP256R1())
    msg = "reward_amount=5&transaction_id=abc&user_id=u1&custom_data=n1"
    good = _signed(private, msg)
    assert asyncio.run(verify_callback(good.replace("reward_amount=5", "reward_amount=500"), _keys(private))) is None
    other = ec.generate_private_key(ec.SECP256R1())
    assert asyncio.run(verify_callback(good, _keys(other))) is None
    assert asyncio.run(verify_callback(good, _keys(private, key_id="999"))) is None
    assert asyncio.run(verify_callback("no_signature_here=1", _keys(private))) is None
