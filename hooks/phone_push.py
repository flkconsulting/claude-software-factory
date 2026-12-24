"""Encrypted messages to the phone through Pushover (https://pushover.net/api#e2ee).

Title and text leave the machine only encrypted; if that fails, nothing is sent.
Token, user and key come from the macOS keychain and never appear in arguments,
files, logs or error texts. Python has no AES of its own, so CommonCrypto does it;
the openssl command would show the key in the process list.
"""
from __future__ import annotations

import base64
import ctypes
import gzip
import hmac
import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from http.client import HTTPException
from urllib.parse import quote, urlencode

API = "https://api.pushover.net/1"
SERVICE = "software-factory.pushover"
HTTP_TIMEOUT = 10
KEYCHAIN_TIMEOUT = 5
TEXT_BYTES = 500  # Base64 of it stays well below the 1024 characters Pushover allows


@dataclass(frozen=True)
class Keys:
    token: str = field(repr=False)
    user: str = field(repr=False)
    key: bytes = field(repr=False)


class PushError(Exception):
    """The text is "http <status>", "network" (not connected), "no answer", "keys" or
    "encryption", never more.

    permanent: the same request would fail again.
    unclear: the message may have arrived although we got no confirmation.
    """

    def __init__(self, reason: str, permanent: bool, unclear: bool = False):
        super().__init__(reason)
        self.permanent, self.unclear = permanent, unclear


def load_keys(run=subprocess.run) -> Keys:
    values = {}
    for account in ("token", "user", "key"):
        try:
            done = run(["/usr/bin/security", "find-generic-password", "-s", SERVICE,
                        "-a", account, "-w"], capture_output=True, text=True,
                       timeout=KEYCHAIN_TIMEOUT)
        except (OSError, subprocess.SubprocessError):  # slow or locked keychain
            raise PushError("keys", False) from None
        values[account] = done.stdout.strip() if done.returncode == 0 else ""
    if not values["token"] or not values["user"] \
            or not re.fullmatch(r"[0-9A-Fa-f]{64}", values["key"]):
        raise PushError("keys", True)
    return Keys(values["token"], values["user"], bytes.fromhex(values["key"]))


def common_crypto_aes(key: bytes, iv: bytes, data: bytes) -> bytes:
    """AES-256-CBC with PKCS7 padding."""
    lib = ctypes.CDLL("/usr/lib/libSystem.dylib")
    lib.CCCrypt.restype = ctypes.c_int32
    lib.CCCrypt.argtypes = [
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_size_t,
        ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_size_t)]
    out, moved = ctypes.create_string_buffer(len(data) + 16), ctypes.c_size_t(0)
    # kCCEncrypt = 0, kCCAlgorithmAES = 0, kCCOptionPKCS7Padding = 1
    status = lib.CCCrypt(0, 0, 1, key, len(key), iv, data, len(data), out, len(out),
                         ctypes.byref(moved))
    if status != 0:
        raise PushError("encryption", True)
    return out.raw[:moved.value]


def encrypt(plain: str, key: bytes, iv: bytes | None = None, aes=None) -> str:
    try:
        iv = iv or os.urandom(16)
        body = (aes or common_crypto_aes)(key, iv, gzip.compress(plain.encode("utf-8")))
        mac = hmac.new(key, iv + body, "sha256").digest()
        return base64.b64encode(iv + body + mac).decode("ascii")
    except Exception:
        raise PushError("encryption", True) from None


def _http(url: str, fields: dict | None = None) -> tuple[int, dict]:
    """POST with fields, GET without; (status, JSON body)."""
    data = urlencode(fields).encode("ascii") if fields is not None else None
    try:
        with urllib.request.urlopen(url, data=data, timeout=HTTP_TIMEOUT) as answer:
            status, raw = answer.status, answer.read()
    except urllib.error.HTTPError as e:
        return e.code, {}
    try:
        body = json.loads(raw)
    except ValueError:
        body = {}
    return status, body if isinstance(body, dict) else {}


def _call(http, url: str, fields: dict | None = None) -> dict:
    # "from None": the original error can carry the address, and with it the token.
    try:
        status, body = http(url, fields)
    except urllib.error.URLError:  # raised while connecting or sending the request
        raise PushError("network", False) from None
    except (OSError, HTTPException, ValueError):
        raise PushError("no answer", False, unclear=True) from None
    if status != 200:
        rejected = 400 <= status < 500
        raise PushError(f"http {status}", rejected, unclear=not rejected)
    return body


def _cut(text: str) -> str:
    return text.encode("utf-8")[:TEXT_BYTES].decode("utf-8", "ignore")


def send(keys: Keys, title: str, text: str, retry: int, expire: int, http=_http) -> str | None:
    """Returns the receipt of a repeating message, None for a simple one (expire 0)."""
    fields = {"token": keys.token, "user": keys.user, "encrypted": "1",
              "title": encrypt(_cut(title), keys.key), "message": encrypt(_cut(text), keys.key),
              "priority": "2" if expire else "0"}
    if expire:
        fields.update(retry=str(retry), expire=str(expire))
    body = _call(http, f"{API}/messages.json", fields)
    if not expire:
        return None
    receipt = body.get("receipt")
    if not isinstance(receipt, str) or not receipt:
        # Accepted but not controllable: sending again at once would only ring twice.
        raise PushError("http 200", True)
    return receipt


def receipt_state(keys: Keys, receipt: str, http=_http) -> str:
    body = _call(http, f"{API}/receipts/{quote(receipt, safe='')}.json?"
                       + urlencode({"token": keys.token}))
    if body.get("acknowledged") == 1:
        return "acked"
    return "expired" if body.get("expired") == 1 else "active"


def cancel(keys: Keys, receipt: str, http=_http) -> None:
    _call(http, f"{API}/receipts/{quote(receipt, safe='')}/cancel.json", {"token": keys.token})
