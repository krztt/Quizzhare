"""Self-describing encrypted envelope for Quizzhare backups.

Layout: MAGIC (4 bytes) + header length (4 bytes, big-endian) + UTF-8 JSON header
+ AES-256-GCM ciphertext and tag. The header is authenticated as AAD, so a wrong
passphrase or any changed header/ciphertext byte fails verification.
"""
import base64
import hashlib
import json
import os
import struct

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"QZB2"
LEGACY_MAGIC = b"QZB1"
ENVELOPE_VERSION = 1
CIPHER_NAME = "AES-256-GCM"
KDF_NAME = "scrypt"
SCRYPT_N = 2 ** 15
SCRYPT_R = 8
SCRYPT_P = 1
SALT_BYTES = 16
NONCE_BYTES = 12
KEY_BYTES = 32
TAG_BYTES = 16
MAX_PAYLOAD_BYTES = 256 * 1024 * 1024
_MAX_HEADER_BYTES = 8192
_MAX_SCRYPT_N = 2 ** 18
_MIN_SCRYPT_N = 1024
_MAX_SCRYPT_MEMORY_BYTES = 256 * 1024 * 1024

_MISSING_PASSWORD_MESSAGE = "Enter the backup passphrase."
_DAMAGED_MESSAGE = "Backup file is damaged."
_NOT_BACKUP_MESSAGE = "This is not a Quizzhare encrypted backup file."
_WRONG_PASSWORD_MESSAGE = "Wrong passphrase or damaged backup file."
_LEGACY_PHASE4_MESSAGE = (
		"This backup was made with the old Phase 4 backup format. This version of "
		"Quizzhare cannot restore it. To keep using it, restore it with the older "
		"Phase 4 version of Quizzhare, then create a new backup in this version."
	)


class CryptoError(ValueError):
	def __init__(self, message: str, code: str = "crypto_error"):
		super().__init__(message)
		self.code = code


def _require_password(password) -> str:
	value = password if isinstance(password, str) else ""
	if not value:
		raise CryptoError(_MISSING_PASSWORD_MESSAGE, "missing_password")
	return value


def _b64encode(data: bytes) -> str:
	return base64.b64encode(data).decode("ascii")


def _b64decode(text) -> bytes:
	if not isinstance(text, str):
		raise CryptoError(_DAMAGED_MESSAGE, "tampered")
	try:
		return base64.b64decode(text, validate=True)
	except (ValueError, TypeError) as error:
		raise CryptoError(_DAMAGED_MESSAGE, "tampered") from error


def _derive_key(password: str, salt: bytes, n, r, p) -> bytes:
	if not all(isinstance(value, int) and not isinstance(value, bool) for value in (n, r, p)):
		raise CryptoError(_DAMAGED_MESSAGE, "tampered")
	if n < _MIN_SCRYPT_N or n > _MAX_SCRYPT_N or n & (n - 1) != 0:
		raise CryptoError(_DAMAGED_MESSAGE, "tampered")
	if r < 1 or r > 32 or p < 1 or p > 16 or 128 * n * r >= _MAX_SCRYPT_MEMORY_BYTES:
		raise CryptoError(_DAMAGED_MESSAGE, "tampered")
	try:
		return hashlib.scrypt(
			password.encode("utf-8"),
			salt=salt,
			n=n,
			r=r,
			p=p,
			maxmem=_MAX_SCRYPT_MEMORY_BYTES,
			dklen=KEY_BYTES,
		)
	except (ValueError, MemoryError) as error:
		raise CryptoError(_DAMAGED_MESSAGE, "tampered") from error


def _check_version(version) -> None:
	if not isinstance(version, int) or isinstance(version, bool):
		raise CryptoError(_DAMAGED_MESSAGE, "tampered")
	if version > ENVELOPE_VERSION:
		raise CryptoError(
			f"This backup uses a newer format (version {version}). Update the app before restoring it.",
			"unsupported_version",
		)
	if version != ENVELOPE_VERSION:
		raise CryptoError(
			f"Backup format version {version} is not supported.",
			"unsupported_version",
		)


def encrypt_bytes(plaintext: bytes, password: str) -> bytes:
	passphrase = _require_password(password)
	data = bytes(plaintext)
	if len(data) > MAX_PAYLOAD_BYTES:
		raise CryptoError(
			"Backup is too large. Turn off Include source PDFs and try again.",
			"too_large",
		)
	salt = os.urandom(SALT_BYTES)
	nonce = os.urandom(NONCE_BYTES)
	header = {
		"format_version": ENVELOPE_VERSION,
		"kdf": {"name": KDF_NAME, "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P, "salt": _b64encode(salt)},
		"cipher": {"name": CIPHER_NAME, "nonce": _b64encode(nonce)},
		"payload_length": len(data),
	}
	header_bytes = json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8")
	aad = MAGIC + struct.pack(">I", len(header_bytes)) + header_bytes
	key = _derive_key(passphrase, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
	try:
		ciphertext = AESGCM(key).encrypt(nonce, data, aad)
	finally:
		del key
	return aad + ciphertext


def decrypt_bytes(blob: bytes, password: str) -> bytes:
	passphrase = _require_password(password)
	if not isinstance(blob, (bytes, bytearray)):
		raise CryptoError(_NOT_BACKUP_MESSAGE, "not_backup")
	raw = bytes(blob)
	if raw[:len(LEGACY_MAGIC)] == LEGACY_MAGIC:
		raise CryptoError(_LEGACY_PHASE4_MESSAGE, "legacy_phase4")
	if len(raw) < len(MAGIC) + 4 + TAG_BYTES or raw[:len(MAGIC)] != MAGIC:
		raise CryptoError(_NOT_BACKUP_MESSAGE, "not_backup")
	header_len = struct.unpack(">I", raw[4:8])[0]
	if header_len <= 0 or header_len > _MAX_HEADER_BYTES or len(raw) < 8 + header_len + TAG_BYTES:
		raise CryptoError(_DAMAGED_MESSAGE, "tampered")
	header_bytes = raw[8:8 + header_len]
	try:
		header = json.loads(header_bytes.decode("utf-8"))
	except (ValueError, UnicodeDecodeError) as error:
		raise CryptoError(_DAMAGED_MESSAGE, "tampered") from error
	if not isinstance(header, dict):
		raise CryptoError(_DAMAGED_MESSAGE, "tampered")
	_check_version(header.get("format_version"))
	kdf = header.get("kdf")
	cipher = header.get("cipher")
	payload_length = header.get("payload_length")
	if (
		not isinstance(kdf, dict)
		or not isinstance(cipher, dict)
		or not isinstance(payload_length, int)
		or isinstance(payload_length, bool)
	):
		raise CryptoError(_DAMAGED_MESSAGE, "tampered")
	if kdf.get("name") != KDF_NAME or cipher.get("name") != CIPHER_NAME:
		raise CryptoError("Backup file uses unsupported encryption settings.", "unsupported_version")
	salt = _b64decode(kdf.get("salt"))
	nonce = _b64decode(cipher.get("nonce"))
	if len(salt) != SALT_BYTES or len(nonce) != NONCE_BYTES:
		raise CryptoError(_DAMAGED_MESSAGE, "tampered")
	expected_payload = len(raw) - 8 - header_len - TAG_BYTES
	if payload_length < 0 or payload_length != expected_payload:
		raise CryptoError(_DAMAGED_MESSAGE, "tampered")
	if payload_length > MAX_PAYLOAD_BYTES:
		raise CryptoError("Backup is too large to open safely.", "too_large")
	key = _derive_key(passphrase, salt, kdf.get("n"), kdf.get("r"), kdf.get("p"))
	try:
		return AESGCM(key).decrypt(nonce, raw[8 + header_len:], raw[:8 + header_len])
	except InvalidTag as error:
		raise CryptoError(_WRONG_PASSWORD_MESSAGE, "wrong_password") from error
	finally:
		del key
