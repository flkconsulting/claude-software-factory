import base64
import io
import json
import subprocess
import urllib.parse
from types import SimpleNamespace

import pytest

from sf_status import devops_auth, devops_cli
from sf_status.devops_client import DevopsError
from test_devops_client import SECRET, FakeTransport, settings


@pytest.fixture(autouse=True)
def clear_cache():
    devops_auth._CACHE.clear()


@pytest.fixture
def fake_openssl(monkeypatch):
    calls = []

    def run(cmd, **kw):
        calls.append((cmd, kw))
        if cmd[:2] == ["openssl", "x509"]:
            return SimpleNamespace(returncode=0, stdout=b"DER-BYTES", stderr=b"")
        return SimpleNamespace(returncode=0, stdout=b"SIGNATURE", stderr=b"")
    monkeypatch.setattr(subprocess, "run", run)
    return calls


def token_reply(expires_in=3600):
    return {"access_token": SECRET, "expires_in": expires_in, "token_type": "Bearer"}


def test_sp_assertion_signed_and_cached(tmp_path, fake_openssl):
    t = FakeTransport(token_reply(), token_reply())
    s = settings(tmp_path)
    assert devops_auth.token_service_principal(s, t, 1000.0) == SECRET
    assert devops_auth.token_service_principal(s, t, 1000.0 + 3000) == SECRET
    assert len(t.calls) == 1
    cmds = [c[0] for c in fake_openssl]
    assert ["openssl", "dgst", "-sha256", "-sign", str(s.credential)] in cmds
    c = t.calls[0]
    assert c["method"] == "POST" and "login.microsoftonline.com/t-1/oauth2/v2.0/token" in c["url"]
    form = urllib.parse.parse_qs(c["body"].decode())
    assert form["scope"] == ["499b84ac-1321-427f-aa17-267ca6975798/.default"]
    assert form["grant_type"] == ["client_credentials"] and form["client_id"] == ["c-1"]
    head, body, sig = form["client_assertion"][0].split(".")
    pad = lambda x: x + "=" * (-len(x) % 4)
    assert json.loads(base64.urlsafe_b64decode(pad(head)))["alg"] == "RS256"
    claims = json.loads(base64.urlsafe_b64decode(pad(body)))
    assert claims["iss"] == "c-1" and claims["aud"].endswith("/t-1/oauth2/v2.0/token")
    assert base64.urlsafe_b64decode(pad(sig)) == b"SIGNATURE"


def test_sp_token_refreshed_after_expiry(tmp_path, fake_openssl):
    t = FakeTransport(token_reply(3600), token_reply(3600))
    s = settings(tmp_path)
    devops_auth.token_service_principal(s, t, 0.0)
    devops_auth.token_service_principal(s, t, 3600.0 - 30)  # inside the safety margin
    assert len(t.calls) == 2


def test_sp_failures_have_no_secret(tmp_path, fake_openssl):
    t = FakeTransport((400, f"bad {SECRET} client_assertion".encode()))
    with pytest.raises(DevopsError) as e:
        devops_auth.token_service_principal(settings(tmp_path), t, 0.0)
    assert "400" in str(e.value) and SECRET not in str(e.value) and "client_assertion" not in str(e.value)


def test_openssl_failure_is_error_without_stderr(tmp_path, monkeypatch):
    def run(cmd, **kw):
        raise subprocess.CalledProcessError(1, cmd, stderr=f"key {SECRET}".encode())
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(DevopsError) as e:
        devops_auth.token_service_principal(settings(tmp_path), FakeTransport(), 0.0)
    assert SECRET not in str(e.value) and "openssl" in str(e.value)


def test_pat_header_basic(tmp_path):
    f = tmp_path / "pat"
    f.write_text("my-pat\n")
    f.chmod(0o600)
    assert devops_auth.auth_header_pat(f) == "Basic " + base64.b64encode(b":my-pat").decode()
    f.chmod(0o644)
    with pytest.raises(DevopsError, match="600"):
        devops_auth.auth_header_pat(f)


def test_make_token_pat_and_sp(tmp_path, fake_openssl):
    f = tmp_path / "pat"
    f.write_text("my-pat\n")
    f.chmod(0o600)
    assert devops_auth.make_token(settings(tmp_path, auth="pat", credential=f), FakeTransport())() == "my-pat"
    t = FakeTransport(token_reply())
    assert devops_auth.make_token(settings(tmp_path), t)() == SECRET


def test_git_credential_prints_only_password(tmp_path):
    out, err = io.StringIO(), io.StringIO()
    stdin = io.StringIO("protocol=https\nhost=dev.azure.com\n\n")
    rc = devops_cli.git_credential(settings(tmp_path), lambda: SECRET, "get", stdin, out, err)
    assert rc == 0
    lines = out.getvalue().splitlines()
    assert lines and all(l.startswith(("username=", "password=")) for l in lines)
    assert f"password={SECRET}" in lines
    assert SECRET not in err.getvalue()


def test_git_credential_ignores_other_hosts_and_operations(tmp_path):
    for op, text in (("get", "host=example.org\n\n"), ("store", "host=dev.azure.com\n\n"), ("erase", "\n")):
        out = io.StringIO()
        assert devops_cli.git_credential(settings(tmp_path), lambda: SECRET, op, io.StringIO(text), out, io.StringIO()) == 0
        assert out.getvalue() == ""


def test_git_credential_error_hides_secret(tmp_path):
    def boom():
        raise DevopsError("sign-in failed: HTTP 400")
    out, err = io.StringIO(), io.StringIO()
    assert devops_cli.git_credential(settings(tmp_path), boom, "get", io.StringIO("host=dev.azure.com\n\n"), out, err) == 1
    assert out.getvalue() == "" and "HTTP 400" in err.getvalue()


def test_git_credential_requires_main(tmp_path, monkeypatch):
    monkeypatch.setattr(devops_cli, "_load_server", lambda: SimpleNamespace(role="workbench", state_dir=tmp_path))
    args = SimpleNamespace(devops_command="git-credential", operation="get", project="proj-a")
    with pytest.raises(SystemExit) as e:
        devops_cli.run(args)
    assert e.value.code == 2


def test_cert_expires_parses_enddate(tmp_path, monkeypatch):
    from datetime import date
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout=b"notAfter=Jan 11 12:00:00 2027 GMT\n", stderr=b"")
    monkeypatch.setattr(subprocess, "run", run)
    assert devops_auth.cert_expires(tmp_path / "c.pem") == date(2027, 1, 11)
    assert calls[0][:4] == ["openssl", "x509", "-enddate", "-noout"]


def test_cert_expires_none_on_any_failure(tmp_path, monkeypatch):
    def boom(cmd, **kw):
        raise subprocess.CalledProcessError(1, cmd, stderr=b"PRIVATE KEY")
    monkeypatch.setattr(subprocess, "run", boom)
    assert devops_auth.cert_expires(tmp_path / "c.pem") is None
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: SimpleNamespace(returncode=0, stdout=b"junk", stderr=b""))
    assert devops_auth.cert_expires(tmp_path / "c.pem") is None


@pytest.mark.parametrize("n,mon", enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1))
def test_cert_expires_all_months_locale_free(tmp_path, monkeypatch, n, mon):
    import locale
    from datetime import date
    for loc in ("de_DE.UTF-8", "de_DE", "German_Germany"):
        try:
            monkeypatch.setattr(locale, "setlocale", locale.setlocale)  # restored by monkeypatch teardown
            locale.setlocale(locale.LC_TIME, loc)
            break
        except locale.Error:
            continue
    out = f"notAfter={mon}  5 12:00:00 2027 GMT\n".encode()
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: SimpleNamespace(returncode=0, stdout=out, stderr=b""))
    try:
        assert devops_auth.cert_expires(tmp_path / "c.pem") == date(2027, n, 5)
    finally:
        locale.setlocale(locale.LC_TIME, "C")


def test_cert_expires_rejects_unknown_month(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: SimpleNamespace(
        returncode=0, stdout=b"notAfter=Xyz 11 12:00:00 2027 GMT\n", stderr=b""))
    assert devops_auth.cert_expires(tmp_path / "c.pem") is None


def az_out(token="tok", **kw):
    return json.dumps({"accessToken": token, **kw})


@pytest.fixture(autouse=True)
def _clear_az_cache():
    devops_auth._AZ_CACHE.clear()


def test_token_azure_cli_passes_tenant(tmp_path):
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, az_out(), "")
    s = settings(tmp_path, auth="azure-cli", tenant="t-1")
    assert devops_auth.token_azure_cli(s, runner=runner) == "tok"
    cmd = calls[0]
    assert cmd[cmd.index("--resource") + 1] == "499b84ac-1321-427f-aa17-267ca6975798"
    assert cmd[cmd.index("--tenant") + 1] == "t-1"


def test_token_azure_cli_failure_hides_output(tmp_path):
    def runner(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, "", "SECRET-DETAIL")
    with pytest.raises(DevopsError) as e:
        devops_auth.token_azure_cli(settings(tmp_path, auth="azure-cli"), runner=runner)
    assert "SECRET-DETAIL" not in str(e.value) and "az login" in str(e.value)


def test_token_azure_cli_asks_az_once_per_process(tmp_path):
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, az_out("tok-1", expires_on=2000), "")
    s = settings(tmp_path, auth="azure-cli", tenant="t-1")
    assert devops_auth.token_azure_cli(s, runner=runner, now=lambda: 1000.0) == "tok-1"
    assert devops_auth.token_azure_cli(s, runner=runner, now=lambda: 1500.0) == "tok-1"
    assert len(calls) == 1
    assert devops_auth.token_azure_cli(s, runner=runner, now=lambda: 1950.0) == "tok-1"  # inside the margin: asks again
    assert len(calls) == 2


def test_token_azure_cli_default_lifetime_without_expiry(tmp_path):
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, az_out("tok-2"), "")
    s = settings(tmp_path, auth="azure-cli")
    devops_auth.token_azure_cli(s, runner=runner, now=lambda: 0.0)
    devops_auth.token_azure_cli(s, runner=runner, now=lambda: 100.0)
    assert len(calls) == 1
    devops_auth.token_azure_cli(s, runner=runner, now=lambda: 290.0)  # 300 s default minus the safety margin
    assert len(calls) == 2


def test_token_azure_cli_expireson_text(tmp_path):
    s = settings(tmp_path, auth="azure-cli")
    runner = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, az_out(expiresOn="2999-01-01 10:00:00.000000"), "")
    assert devops_auth.token_azure_cli(s, runner=runner) == "tok"
    assert devops_auth._AZ_CACHE[s.tenant][1] > 3e10


def test_token_azure_cli_garbage_hides_output_and_is_not_cached(tmp_path):
    s = settings(tmp_path, auth="azure-cli")
    runner = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "not json tok-SECRET", "")
    with pytest.raises(DevopsError) as e:
        devops_auth.token_azure_cli(s, runner=runner)
    assert "tok-SECRET" not in str(e.value) and devops_auth._AZ_CACHE == {}
