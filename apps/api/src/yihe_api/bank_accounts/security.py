"""Authenticated storage and keyed matching for company bank account numbers."""

import base64
import hmac
import os
import unicodedata
from dataclasses import dataclass
from uuid import UUID

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VERSION = "v1"


def normalize_number(value: str) -> str:
    number = unicodedata.normalize("NFKC", value).strip().replace(" ", "")
    if not number or len(number) > 255 or any(not char.isprintable() for char in number):
        raise ValueError("Invalid account number")
    return number


def read_key(name: str) -> bytes:
    try:
        key = base64.b64decode(os.environ[name], validate=True)
    except (KeyError, ValueError):
        raise RuntimeError("Company bank account key unavailable") from None
    if len(key) != 32:
        raise RuntimeError("Company bank account key must be 32 bytes")
    return key


def encryption_key(version: str) -> bytes:
    if version != VERSION:
        raise RuntimeError("Unknown company bank account key version")
    return read_key("ERP_BANK_ACCOUNT_ENCRYPTION_KEY_V1")


@dataclass(frozen=True)
class ProtectedNumber:
    encrypted: bytes
    last4: str
    fingerprint: str
    key_version: str


def context(company_id: UUID, account_id: UUID, version: str) -> bytes:
    return b"company-bank-account:" + company_id.bytes + account_id.bytes + version.encode()


def protect_number(value: str, company_id: UUID, account_id: UUID) -> ProtectedNumber:
    number = normalize_number(value)
    encryption = encryption_key(VERSION)
    fingerprint = read_key("ERP_BANK_ACCOUNT_FINGERPRINT_KEY")
    if hmac.compare_digest(encryption, fingerprint):
        raise RuntimeError("Company bank account keys must be distinct")
    nonce = os.urandom(12)
    ciphertext = AESGCM(encryption).encrypt(
        nonce, number.encode(), context(company_id, account_id, VERSION)
    )
    return ProtectedNumber(
        nonce + ciphertext,
        number[-4:] if len(number) > 4 else "",
        hmac.digest(fingerprint, company_id.bytes + number.encode(), "sha256").hex(),
        VERSION,
    )


def reveal_number(value: bytes, company_id: UUID, account_id: UUID, version: str) -> str:
    return (
        AESGCM(encryption_key(version))
        .decrypt(value[:12], value[12:], context(company_id, account_id, version))
        .decode()
    )
