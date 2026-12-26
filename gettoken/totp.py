"""RFC 6238 TOTP, generated locally without transmitting the shared secret."""
import base64
import binascii
import hashlib
import hmac
import struct
import time


def decode_secret(secret: str) -> bytes:
    normalized = "".join(secret.split()).upper().rstrip("=")
    if not normalized:
        raise ValueError("2FA 密钥不能为空。")
    try:
        key = base64.b32decode(normalized + "=" * (-len(normalized) % 8))
    except (ValueError, binascii.Error):
        raise ValueError("2FA 密钥必须是 Base32 格式。") from None
    if len(key) < 10:
        raise ValueError("2FA 密钥过短。")
    return key


def totp(secret: str, timestamp: float | None = None, *, digits: int = 6,
         algorithm: str = "sha1", period: int = 30) -> str:
    timestamp = time.time() if timestamp is None else timestamp
    digest = hmac.new(decode_secret(secret), struct.pack(">Q", int(timestamp // period)),
                      getattr(hashlib, algorithm)).digest()
    offset = digest[-1] & 15
    number = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7fffffff
    return str(number % (10 ** digits)).zfill(digits)


CARD_FORMATS = {"auto": "自动识别", "legacy": "账号----密码----2FA",
                "full": "账号----密码----邮箱密码---2FA",
                "mail": "账号----邮箱密码----密码",
                "mailtotp": "账号----邮箱密码----密码----2FA"}


def mailbox_provider(email: str) -> str | None:
    return {"mail.com": "mail.com", "email.com": "mail.com", "gmx.com": "gmx.com"}.get(
        email.strip().rsplit("@", 1)[-1].lower())


def parse_card(card: str, card_format: str = "auto") -> dict:
    if card_format not in CARD_FORMATS:
        raise ValueError("未知卡密格式。")
    parts = card.strip().split("----")
    if len(parts) < 3:
        raise ValueError("请按所选格式提供至少三个字段。")
    if card_format == "auto":
        # Keep legacy trailing labels compatible, before considering the new formats.
        fourth_is_secret = False
        if len(parts) >= 4:
            try:
                decode_secret(parts[3])
                fourth_is_secret = True
            except ValueError:
                pass
        try:
            if fourth_is_secret:
                raise ValueError
            decode_secret(parts[2])
            card_format = "legacy"
        except ValueError:
            if len(parts) >= 4 and parts[3].strip().lower() not in ("账号", "密码", "2fa码"):
                card_format = "full"
            elif "---" in parts[2]:
                card_format = "full"
            elif mailbox_provider(parts[0]):
                card_format = "mail"
            else:
                # Preserve validation of legacy cards with malformed secrets.
                card_format = "legacy"
    email, password, secret, mail_password = parts[0].strip(), parts[1], "", ""
    if card_format == "legacy":
        secret = parts[2].strip()
        decode_secret(secret)
    elif card_format == "full":
        if "---" in parts[2]:
            mail_password, secret = parts[2].rsplit("---", 1)
        elif len(parts) >= 4:
            mail_password, secret = parts[2:4]
        else:
            raise ValueError("第二类需要账号、密码、邮箱密码和 2FA 密钥。")
        secret = secret.strip()
        decode_secret(secret)
    elif card_format == "mailtotp":
        if len(parts) < 4:
            raise ValueError("第四类需要账号、邮箱密码、密码和 2FA 密钥。")
        mail_password, password, secret = parts[1], parts[2], parts[3]
        secret = secret.strip()
        decode_secret(secret)
    else:
        mail_password, password = parts[1:3]
    if "@" not in email or not password:
        raise ValueError("邮箱或密码格式不正确。")
    if card_format != "legacy" and not mail_password:
        raise ValueError("邮箱密码不能为空。")
    if mail_password and not mailbox_provider(email):
        raise ValueError("自动邮箱验证仅支持 mail.com、email.com 和 gmx.com。")
    result = {"email": email, "password": password, "totp_secret": secret}
    if mail_password:
        result["mail_password"] = mail_password
    return result
