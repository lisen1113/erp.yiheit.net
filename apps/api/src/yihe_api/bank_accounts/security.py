"""Authenticated storage and keyed matching for company bank account numbers."""

import base64
import hmac
import os
import re
import unicodedata
from dataclasses import dataclass
from uuid import UUID

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

INITIAL_VERSION = "v1"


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


def active_key_version() -> str:
    version = os.environ.get("ERP_BANK_ACCOUNT_ACTIVE_KEY_VERSION", INITIAL_VERSION)
    encryption_key(version)
    return version


def encryption_key(version: str) -> bytes:
    if not re.fullmatch(r"v[1-9][0-9]{0,6}", version):
        raise RuntimeError("Unknown company bank account key version")
    return read_key(f"ERP_BANK_ACCOUNT_ENCRYPTION_KEY_{version.upper()}")


@dataclass(frozen=True)
class ProtectedNumber:
    encrypted: bytes
    last4: str
    fingerprint: str
    key_version: str


def context(company_id: UUID, account_id: UUID, version: str) -> bytes:
    return b"company-bank-account:" + company_id.bytes + account_id.bytes + version.encode()


def encrypt_number(number: str, company_id: UUID, record_id: UUID, version: str) -> bytes:
    encryption = encryption_key(version)
    fingerprint_key = read_key("ERP_BANK_ACCOUNT_FINGERPRINT_KEY")
    if hmac.compare_digest(encryption, fingerprint_key):
        raise RuntimeError("Company bank account keys must be distinct")
    nonce = os.urandom(12)
    return nonce + AESGCM(encryption).encrypt(
        nonce, number.encode(), context(company_id, record_id, version)
    )


def protect_number(value: str, company_id: UUID, account_id: UUID) -> ProtectedNumber:
    number = normalize_number(value)
    version = active_key_version()
    fingerprint_key = read_key("ERP_BANK_ACCOUNT_FINGERPRINT_KEY")
    return ProtectedNumber(
        encrypt_number(number, company_id, account_id, version),
        number[-4:] if len(number) > 4 else "",
        hmac.digest(fingerprint_key, company_id.bytes + number.encode(), "sha256").hex(),
        version,
    )


def reveal_number(value: bytes, company_id: UUID, account_id: UUID, version: str) -> str:
    return (
        AESGCM(encryption_key(version))
        .decrypt(value[:12], value[12:], context(company_id, account_id, version))
        .decode()
    )
