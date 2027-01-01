"""TOTP MFA primitives and encrypted secret storage."""
from __future__ import annotations
import base64, hashlib, hmac, secrets, struct, time
from cryptography.fernet import Fernet, InvalidToken
RECOVERY_CODE_COUNT = 10
RECOVERY_HASH_ITERATIONS = 300_000
TOTP_PERIOD_SECONDS = 30
TOTP_DIGITS = 6
class MFAConfigurationError(RuntimeError): pass
def _fernet(key):
    if not key: raise MFAConfigurationError("MFA 加密密钥未配置；请设置 XUANJIE_MFA_ENCRYPTION_KEY")
    try:
        raw = key.encode("ascii") if isinstance(key, str) else key
        if len(base64.urlsafe_b64decode(raw)) != 32: raise ValueError("invalid key length")
        return Fernet(raw)
    except (ValueError, TypeError, UnicodeError) as exc:
        raise MFAConfigurationError("MFA 加密密钥格式无效；必须是 Fernet 生成的 URL-safe Base64 密钥") from exc
def encrypt_totp_secret(secret, key): return _fernet(key).encrypt(secret.encode("ascii")).decode("ascii")
def decrypt_totp_secret(ciphertext, key):
    try: return _fernet(key).decrypt(ciphertext.encode("ascii")).decode("ascii")
    except InvalidToken as exc: raise MFAConfigurationError("MFA 密文无法解密；请检查密钥是否与启用时一致") from exc
def generate_totp_secret(): return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")
def provisioning_uri(secret, username, issuer="星海玄界"):
    from urllib.parse import quote
    label = quote(f"{issuer}:{username}", safe="")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer, safe='')}&algorithm=SHA1&digits=6&period=30"
def totp_code(secret, timestamp=None):
    timestamp = int(time.time()) if timestamp is None else int(timestamp)
    key = base64.b32decode(secret + "=" * ((8-len(secret)%8)%8), casefold=True)
    digest = hmac.new(key, struct.pack(">Q", timestamp//TOTP_PERIOD_SECONDS), hashlib.sha1).digest()
    offset = digest[-1] & 15
    binary = struct.unpack(">I", digest[offset:offset+4])[0] & 0x7fffffff
    return str(binary % (10**TOTP_DIGITS)).zfill(TOTP_DIGITS)
def matching_totp_step(secret, code, timestamp=None):
    candidate = str(code).strip()
    if len(candidate)!=6 or not candidate.isdigit(): return None
    now = int(time.time()) if timestamp is None else int(timestamp)
    current_step = now // TOTP_PERIOD_SECONDS
    matches = [step for step in (current_step-1,current_step,current_step+1)
        if hmac.compare_digest(totp_code(secret, step*TOTP_PERIOD_SECONDS), candidate)]
    return max(matches) if matches else None


def verify_totp(secret, code, timestamp=None):
    return matching_totp_step(secret, code, timestamp) is not None
def generate_recovery_codes():
    codes = []
    for _ in range(RECOVERY_CODE_COUNT):
        value = secrets.token_hex(16).upper()
        codes.append("-".join(value[index:index+8] for index in range(0,32,8)))
    return codes
def hash_recovery_code(code, salt=None):
    salt = salt or secrets.token_bytes(16)
    normalized = code.replace("-", "").strip().upper()
    digest = hashlib.pbkdf2_hmac("sha256", normalized.encode("ascii"), salt, RECOVERY_HASH_ITERATIONS)
    return f"pbkdf2_sha256${RECOVERY_HASH_ITERATIONS}${salt.hex()}${digest.hex()}"
def verify_recovery_code(code, encoded):
    try:
        algorithm, iterations, salt_hex, digest_hex = encoded.split("$",3)
        rounds = int(iterations)
        if algorithm!="pbkdf2_sha256" or rounds<RECOVERY_HASH_ITERATIONS: return False
        normalized = code.replace("-", "").strip().upper()
        candidate = hashlib.pbkdf2_hmac("sha256", normalized.encode("ascii"), bytes.fromhex(salt_hex), rounds).hex()
        return hmac.compare_digest(candidate, digest_hex)
    except (ValueError,TypeError,UnicodeError): return False
