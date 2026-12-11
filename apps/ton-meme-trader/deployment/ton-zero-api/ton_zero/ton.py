"""TON address validation.

Two forms are accepted:

* user-friendly: 48 base64url characters (``EQ…`` / ``UQ…``) that decode to
  1 tag byte + 1 workchain byte + 32 hash bytes + 2 CRC16 bytes;
* raw: ``<workchain>:<64 hex chars>``.

Anything else is rejected before a network call is attempted, and the CRC16
checksum is verified so typos and hand-edited addresses cannot reach the market
provider.
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass

from .errors import ValidationError

FRIENDLY_RE = re.compile(r"^[A-Za-z0-9_-]{48}$")
RAW_RE = re.compile(r"^(-?\d{1,3}):([0-9a-fA-F]{64})$")

TAG_BOUNCEABLE = 0x11
TAG_NON_BOUNCEABLE = 0x51
TAG_BOUNCEABLE_TESTNET = 0x91
TAG_NON_BOUNCEABLE_TESTNET = 0xD1
_MAINNET_TAGS = {TAG_BOUNCEABLE, TAG_NON_BOUNCEABLE}
_TESTNET_TAGS = {TAG_BOUNCEABLE_TESTNET, TAG_NON_BOUNCEABLE_TESTNET}

MAX_ADDRESS_LENGTH = 128


def crc16_xmodem(data: bytes) -> int:
    """CRC16/XMODEM used by TON user-friendly addresses."""
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


@dataclass(frozen=True)
class TonAddress:
    raw: str            # canonical "workchain:hash" lowercase
    friendly: str       # the form the caller supplied
    workchain: int
    hash_hex: str
    bounceable: bool
    testnet: bool

    @property
    def short(self) -> str:
        return f"{self.friendly[:4]}…{self.friendly[-4:]}"


def _decode_friendly(text: str) -> TonAddress:
    padding = "=" * (-len(text) % 4)
    try:
        payload = base64.urlsafe_b64decode(text + padding)
    except (binascii.Error, ValueError) as exc:
        raise ValidationError(
            "عنوان TON غير صالح: تعذر فك ترميز base64.",
            details={"address": text[:MAX_ADDRESS_LENGTH]},
        ) from exc
    if len(payload) != 36:
        raise ValidationError(
            "عنوان TON غير صالح: الطول المتوقع 36 بايت بعد فك الترميز.",
            details={"length": len(payload)},
        )
    tag = payload[0]
    workchain = int.from_bytes(payload[1:2], "big", signed=True)
    body, checksum = payload[:34], int.from_bytes(payload[34:36], "big")
    if crc16_xmodem(body) != checksum:
        raise ValidationError("عنوان TON غير صالح: فشل التحقق من checksum (CRC16).")
    if tag not in _MAINNET_TAGS and tag not in _TESTNET_TAGS:
        raise ValidationError(
            "عنوان TON غير صالح: بايت النوع غير معروف.",
            details={"tag": tag},
        )
    hash_hex = payload[2:34].hex()
    return TonAddress(
        raw=f"{workchain}:{hash_hex}",
        friendly=text,
        workchain=workchain,
        hash_hex=hash_hex,
        bounceable=tag in {TAG_BOUNCEABLE, TAG_BOUNCEABLE_TESTNET},
        testnet=tag in _TESTNET_TAGS,
    )


def parse_ton_address(value: str) -> TonAddress:
    """Parse a jetton master address, raising ``ValidationError`` when invalid."""
    text = str(value or "").strip()
    if not text:
        raise ValidationError("أدخل عنوان عقد Jetton.")
    if len(text) > MAX_ADDRESS_LENGTH:
        raise ValidationError("عنوان العقد أطول من الحد المسموح.")

    raw_match = RAW_RE.fullmatch(text)
    if raw_match:
        workchain = int(raw_match.group(1))
        hash_hex = raw_match.group(2).lower()
        return TonAddress(
            raw=f"{workchain}:{hash_hex}",
            friendly=text,
            workchain=workchain,
            hash_hex=hash_hex,
            bounceable=False,
            testnet=workchain != 0,
        )

    if FRIENDLY_RE.fullmatch(text):
        parsed = _decode_friendly(text)
        if parsed.testnet:
            raise ValidationError(
                "هذا عنوان Testnet. TON ZERO يحلل أزواج TON على Mainnet فقط.",
            )
        if parsed.workchain != 0:
            raise ValidationError("عنوان العقد يجب أن يكون على workchain 0 (basechain).")
        return parsed

    raise ValidationError(
        "عنوان TON غير صالح. استخدم عنوان Jetton بصيغة EQ…/UQ… (48 حرفاً) أو 0:<64 hex>.",
    )


def is_valid_ton_address(value: str) -> bool:
    try:
        parse_ton_address(value)
    except ValidationError:
        return False
    return True


def address_key(value: str) -> str:
    """Canonical key for deduplication, tolerant of both address forms."""
    try:
        return parse_ton_address(value).raw
    except ValidationError:
        return str(value or "").strip().lower()
