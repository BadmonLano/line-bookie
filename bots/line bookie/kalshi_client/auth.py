"""auth.py - RSA-PSS request signing (same scheme as the OG sign_request). Secrets never logged."""
import base64
import os
import time
from pathlib import Path

_BOTS = Path(__file__).resolve().parents[2]          # workspace\bots
ENV_FILE = _BOTS / ".env"
_loaded = False
_pk = None


def load_env():
    global _loaded
    if not _loaded:
        try:
            from dotenv import load_dotenv
            load_dotenv(ENV_FILE, override=False)
        except ImportError:
            pass
        _loaded = True


def key_id():
    load_env()
    return (os.environ.get("KALSHI_API_KEY_ID") or "").strip()


def key_path():
    load_env()
    p = (os.environ.get("KALSHI_PRIVATE_KEY_PATH") or "").strip()
    return Path(p).expanduser() if p else Path.home() / "kalshi_private_key.pem"


def status():
    """Presence only (no values): {'key_id': bool, 'private_key': bool}."""
    return {"key_id": bool(key_id()), "private_key": key_path().is_file()}


def _private_key():
    global _pk
    if _pk is None:
        from cryptography.hazmat.primitives import serialization
        _pk = serialization.load_pem_private_key(key_path().read_bytes(), password=None)
    return _pk


def headers(method: str, path: str) -> dict:
    """path = full path incl. /trade-api/v2 (query string ignored)."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    ts = str(int(time.time() * 1000))
    msg = ts + method.upper() + path.split("?")[0]
    sig = _private_key().sign(msg.encode(), padding.PSS(mgf=padding.MGF1(hashes.SHA256()),
                              salt_length=padding.PSS.DIGEST_LENGTH), hashes.SHA256())
    return {"KALSHI-ACCESS-KEY": key_id(), "KALSHI-ACCESS-TIMESTAMP": ts,
            "KALSHI-ACCESS-SIGNATURE": base64.b64encode(sig).decode(), "Content-Type": "application/json"}
