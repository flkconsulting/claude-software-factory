import base64
import gzip
import hmac
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.error import URLError
from urllib.parse import urlencode

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "hooks"))
import phone_push  # noqa: E402
from phone_push import Keys, PushError, cancel, encrypt, load_keys, receipt_state, send  # noqa: E402

KEY = bytes(range(32))


class Http:
    def __init__(self, status=200, body=None, error=None):
        self.status, self.error, self.calls = status, error, []
        self.body = {"status": 1, "receipt": "r1"} if body is None else body

    def __call__(self, url, fields=None):
        self.calls.append(SimpleNamespace(url=url, fields=fields, raw=url + urlencode(fields or {})))
        if self.error:
            raise self.error
        return self.status, self.body


@pytest.fixture
def http():
    return Http()


@pytest.fixture
def keys():
    return Keys("tok-secret", "usr-secret", KEY)


@pytest.fixture
def fake_aes(monkeypatch):
    monkeypatch.setattr(phone_push, "common_crypto_aes", lambda key, iv, data: data[::-1])


@pytest.fixture
def broken_aes(monkeypatch):
    def broken(key, iv, data):
        raise OSError("no library")
    monkeypatch.setattr(phone_push, "common_crypto_aes", broken)


def unpack(text):
    """The clear text of a field made with fake_aes."""
    return gzip.decompress(base64.b64decode(text)[16:-32][::-1]).decode()


@pytest.mark.skipif(sys.platform != "darwin", reason="CommonCrypto")
@pytest.mark.parametrize("plain", ["proj-a: Gr\u00fc\u00dfe", "", "x" * 400])
def test_roundtrip_with_openssl(plain):
    raw = base64.b64decode(encrypt(plain, KEY))
    iv, body, mac = raw[:16], raw[16:-32], raw[-32:]
    assert hmac.compare_digest(mac, hmac.new(KEY, iv + body, "sha256").digest())
    out = subprocess.run(["openssl", "enc", "-d", "-aes-256-cbc", "-K", KEY.hex(), "-iv", iv.hex()],
                         input=body, capture_output=True, check=True).stdout
    assert gzip.decompress(out).decode() == plain


def test_iv_is_new_every_time(fake_aes):
    assert encrypt("x", KEY) != encrypt("x", KEY)


def test_send_never_carries_plain_text(http, keys, fake_aes):
    assert send(keys, "Claude", "proj-a: Frage an dich", 900, 10800, http) == "r1"
    f = http.calls[0].fields
    assert http.calls[0].url == "https://api.pushover.net/1/messages.json"
    assert (f["encrypted"], f["priority"], f["retry"], f["expire"]) == ("1", "2", "900", "10800")
    assert (f["token"], f["user"]) == ("tok-secret", "usr-secret")
    assert "proj-a" not in http.calls[0].raw and "Claude" not in f["title"]
    assert (unpack(f["title"]), unpack(f["message"])) == ("Claude", "proj-a: Frage an dich")
    assert set(f) == {"token", "user", "encrypted", "title", "message", "priority", "retry", "expire"}


def test_simple_message_has_no_retry(http, keys, fake_aes):
    assert send(keys, "Claude", "x", 900, 0, http) is None
    assert http.calls[0].fields["priority"] == "0" and "retry" not in http.calls[0].fields


def test_no_encryption_no_request(http, keys, broken_aes):
    with pytest.raises(PushError, match="^encryption$"):
        send(keys, "t", "x", 900, 0, http)
    assert http.calls == []


def test_long_text_is_cut_at_a_character(http, keys, fake_aes):
    send(keys, "t", "x" + "\u00fc" * 400, 900, 0, http)
    assert unpack(http.calls[0].fields["message"]) == "x" + "\u00fc" * 249


@pytest.mark.parametrize("http,permanent,text", [
    (Http(400, {"errors": ["application token is invalid tok-secret"]}), True, "http 400"),
    (Http(429), True, "http 429"), (Http(500), False, "http 500"),
    (Http(error=URLError(TimeoutError("tok-secret"))), False, "network"),
    (Http(error=TimeoutError("tok-secret")), False, "no answer"),
    (Http(200, {"status": 1}), True, "http 200")])
def test_errors(http, permanent, text, keys, fake_aes):
    with pytest.raises(PushError) as e:
        send(keys, "t", "x", 900, 10800, http)
    assert e.value.permanent is permanent and str(e.value) == text


def test_only_a_lost_answer_is_unclear(keys, fake_aes):
    unclear = {}
    for name, http in (("connect", Http(error=URLError("x"))), ("answer", Http(error=TimeoutError())),
                       ("500", Http(500)), ("400", Http(400))):
        with pytest.raises(PushError) as e:
            send(keys, "t", "x", 900, 10800, http)
        unclear[name] = e.value.unclear
    assert unclear == {"connect": False, "answer": True, "500": True, "400": False}


def test_repr_shows_no_values(keys):
    assert "secret" not in repr(keys) and KEY.hex() not in repr(keys) and "x00" not in repr(keys)


@pytest.mark.parametrize("body,state", [
    ({"acknowledged": 0, "expired": 0}, "active"), ({"acknowledged": 1, "expired": 1}, "acked"),
    ({"acknowledged": 0, "expired": 1}, "expired")])
def test_receipt_state(body, state, keys):
    http = Http(200, body)
    assert receipt_state(keys, "r1", http) == state
    assert http.calls[0].url == "https://api.pushover.net/1/receipts/r1.json?token=tok-secret"
    assert http.calls[0].fields is None


def test_cancel(http, keys):
    assert cancel(keys, "r1", http) is None
    assert http.calls[0].url == "https://api.pushover.net/1/receipts/r1/cancel.json"
    assert http.calls[0].fields == {"token": "tok-secret"}
    with pytest.raises(PushError):
        cancel(keys, "r1", Http(500))


def keychain(values, calls=None):
    def run(argv, **kw):
        assert argv[:4] == ["/usr/bin/security", "find-generic-password", "-s", "software-factory.pushover"]
        assert argv[4] == "-a" and argv[6:] == ["-w"] and kw["timeout"] == 5 and kw["capture_output"]
        value = values.get(argv[5])
        return SimpleNamespace(returncode=0 if value is not None else 44, stdout=(value or "") + "\n")
    return run


def test_load_keys():
    k = load_keys(keychain({"token": "t", "user": "u", "key": KEY.hex()}))
    assert (k.token, k.user, k.key) == ("t", "u", KEY)


@pytest.mark.parametrize("values", [
    {}, {"token": "t", "user": "u"}, {"token": "", "user": "u", "key": KEY.hex()},
    {"token": "t", "user": "u", "key": "ab"}, {"token": "t", "user": "u", "key": "g" * 64}])
def test_load_keys_incomplete(values):
    with pytest.raises(PushError, match="^keys$") as e:
        load_keys(keychain(values))
    assert e.value.permanent is True


def test_load_keys_without_keychain():
    def run(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 5)
    with pytest.raises(PushError, match="^keys$") as e:
        load_keys(run)
    assert e.value.permanent is False


def test_http_against_a_local_server():
    """The real transport, on the loopback interface only."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    seen = []

    class Handler(BaseHTTPRequestHandler):
        def answer(self):
            length = int(self.headers.get("Content-Length") or 0)
            seen.append((self.command, self.path, self.rfile.read(length)))
            self.send_response(429 if self.path == "/full" else 200)
            self.end_headers()
            self.wfile.write(b"no json" if self.path == "/odd" else b'{"receipt": "r1"}')
        do_GET = do_POST = answer

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        assert phone_push._http(base + "/m", {"a": "\u00fc +"}) == (200, {"receipt": "r1"})
        assert phone_push._http(base + "/g") == (200, {"receipt": "r1"})
        assert phone_push._http(base + "/odd") == (200, {})
        assert phone_push._http(base + "/full", {})[0] == 429
    finally:
        server.shutdown()
        server.server_close()
    assert seen[0] == ("POST", "/m", b"a=%C3%BC+%2B") and seen[1][0] == "GET"
