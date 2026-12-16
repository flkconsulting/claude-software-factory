"""Sign-in for Azure DevOps: Entra client credentials with a certificate assertion (openssl), or a PAT file."""
import base64
import hashlib
import json
import subprocess
import time
import urllib.parse
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Callable

from .devops_client import DevopsError, TIMEOUT_SECONDS, Transport
from .devops_settings import DevopsSettings

ADO_SCOPE = "499b84ac-1321-427f-aa17-267ca6975798/.default"  # Azure DevOps resource id (probed)
ADO_RESOURCE = "499b84ac-1321-427f-aa17-267ca6975798"
ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
SAFETY_MARGIN = 120.0  # seconds before expiry at which a cached token is no longer used
_CACHE: dict[tuple, tuple[str, float]] = {}
_AZ_CACHE: dict[str, tuple[str, float]] = {}  # per process: tenant -> (token, expiry)
AZ_DEFAULT_LIFETIME = 300.0  # when az gives no usable expiry


def _b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _openssl(cmd: list[str], data: bytes | None = None) -> bytes:
    try:
        return subprocess.run(cmd, input=data, capture_output=True, check=True, timeout=TIMEOUT_SECONDS).stdout
    except (OSError, subprocess.SubprocessError):
        # never include stderr: it may echo key material
        raise DevopsError(f"sign-in failed: openssl {cmd[1]} did not succeed") from None


_MONTHS = {m: i for i, m in enumerate(
    ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}


def _parse_enddate(text: str) -> date:
    """openssl prints 'notAfter=Jan 11 12:00:00 2027 GMT' in English; parse without the locale."""
    mon, day, _clock, year, _tz = text.removeprefix("notAfter=").split()
    return date(int(year), _MONTHS[mon], int(day))


def cert_expires(path: Path) -> date | None:
    """Expiry date of the certificate in the credential file; None on any failure. Never exposes file content."""
    try:
        out = _openssl(["openssl", "x509", "-enddate", "-noout", "-in", str(path)]).decode("ascii").strip()
        return _parse_enddate(out)
    except (DevopsError, ValueError, KeyError, UnicodeDecodeError):
        return None


def _assertion(s: DevopsSettings, now: float) -> str:
    """Signed JWT; the credential file holds private key and certificate (PEM)."""
    der = _openssl(["openssl", "x509", "-in", str(s.credential), "-outform", "DER"])
    head = {"alg": "RS256", "typ": "JWT", "x5t": _b64u(hashlib.sha1(der).digest())}
    claims = {"aud": f"https://login.microsoftonline.com/{s.tenant}/oauth2/v2.0/token", "iss": s.client_id,
              "sub": s.client_id, "jti": str(uuid.uuid4()), "nbf": int(now) - 60, "exp": int(now) + 600}
    signing = f"{_b64u(json.dumps(head).encode())}.{_b64u(json.dumps(claims).encode())}"
    sig = _openssl(["openssl", "dgst", "-sha256", "-sign", str(s.credential)], signing.encode())
    return f"{signing}.{_b64u(sig)}"


def token_service_principal(settings: DevopsSettings, transport: Transport, now: float) -> str:
    key = (settings.tenant, settings.client_id, str(settings.credential))
    cached = _CACHE.get(key)
    if cached and now < cached[1] - SAFETY_MARGIN:
        return cached[0]
    form = urllib.parse.urlencode({
        "client_id": settings.client_id, "scope": ADO_SCOPE, "grant_type": "client_credentials",
        "client_assertion_type": ASSERTION_TYPE, "client_assertion": _assertion(settings, now)}).encode()
    url = f"https://login.microsoftonline.com/{urllib.parse.quote(settings.tenant, safe='')}/oauth2/v2.0/token"
    try:
        status, data = transport.request("POST", url, {"Content-Type": "application/x-www-form-urlencoded"},
                                         form, TIMEOUT_SECONDS)
    except TimeoutError:
        raise DevopsError("sign-in failed: timed out") from None
    if status != 200:
        raise DevopsError(f"sign-in failed: HTTP {status}")
    try:
        got = json.loads(data)
        token, lifetime = got["access_token"], float(got.get("expires_in", 3600))
    except (ValueError, KeyError, TypeError):
        raise DevopsError("sign-in failed: unexpected answer") from None
    _CACHE[key] = (token, now + lifetime)
    return token


def read_pat(path: Path) -> str:
    try:
        mode = Path(path).stat().st_mode & 0o777
        if mode != 0o600:
            raise DevopsError(f"PAT file must have mode 600, not {mode:o}")
        pat = Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        raise DevopsError("PAT file is not readable") from None
    if not pat:
        raise DevopsError("PAT file is empty")
    return pat


def auth_header_pat(path: Path) -> str:
    return "Basic " + base64.b64encode(f":{read_pat(path)}".encode()).decode()


def _az_expiry(got: dict, now: float) -> float:
    """Expiry (epoch seconds) from `az ... -o json`; about five minutes when it is missing or unreadable."""
    try:
        if isinstance(got.get("expires_on"), (int, float)):
            return float(got["expires_on"])
        return datetime.fromisoformat(str(got["expiresOn"])).timestamp()  # az prints local time
    except (KeyError, ValueError, TypeError, OSError, OverflowError):
        return now + AZ_DEFAULT_LIFETIME


def token_azure_cli(settings: DevopsSettings, runner=subprocess.run, now: Callable[[], float] = time.time) -> str:
    """Access token of the signed-in Azure CLI user, asked once per process until shortly before expiry.
    az output is never passed on."""
    cached = _AZ_CACHE.get(settings.tenant)
    if cached and now() < cached[1] - SAFETY_MARGIN:
        return cached[0]
    cmd = ["az", "account", "get-access-token", "--resource", ADO_RESOURCE]
    if settings.tenant:
        cmd += ["--tenant", settings.tenant]
    cmd += ["-o", "json"]
    token, expiry = "", 0.0
    try:
        done = runner(cmd, capture_output=True, text=True, timeout=TIMEOUT_SECONDS)
        if done.returncode == 0:
            got = json.loads(done.stdout or "")
            token = str(got.get("accessToken") or "").strip() if isinstance(got, dict) else ""
            expiry = _az_expiry(got, now()) if token else 0.0
    except (OSError, subprocess.SubprocessError, ValueError):
        token = ""
    if not token:
        raise DevopsError("az login needed: no Azure DevOps token from the Azure CLI")
    _AZ_CACHE[settings.tenant] = (token, expiry)
    return token


def make_token(settings: DevopsSettings, transport: Transport) -> Callable[[], str]:
    """Callable returning the bare secret (Entra access token, or the PAT) for the client and git-credential."""
    if settings.auth == "pat":
        return lambda: read_pat(settings.credential)
    if settings.auth == "azure-cli":
        return lambda: token_azure_cli(settings)
    return lambda: token_service_principal(settings, transport, time.time())
