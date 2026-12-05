import hashlib
from datetime import datetime, timedelta, timezone
import ipaddress
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
import pytest

from tallybadger import tls

NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)
SANS = ["books", "books.lan", "192.168.1.20", "localhost", "127.0.0.1", "app"]


def make_pair(names, *, not_before=NOW - timedelta(days=1), not_after=NOW + timedelta(days=90)):
    key = ec.generate_private_key(ec.SECP256R1())
    alt_names = []
    for name in names:
        try:
            alt_names.append(x509.IPAddress(ipaddress.ip_address(name)))
        except ValueError:
            alt_names.append(x509.DNSName(name))
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])])
    cert = (
        x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(not_before).not_valid_after(not_after)
        .add_extension(x509.SubjectAlternativeName(alt_names), critical=False)
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    )
    return cert.public_bytes(serialization.Encoding.PEM), key_pem


def write_pair(directory: Path, cert_pem: bytes, key_pem: bytes) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "in-cert.pem").write_bytes(cert_pem)
    (directory / "in-key.pem").write_bytes(key_pem)
    return directory / "in-cert.pem", directory / "in-key.pem"


def load_cert(path: Path) -> x509.Certificate:
    return x509.load_pem_x509_certificates(path.read_bytes())[0]


def cert_names(cert: x509.Certificate) -> set[str]:
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    return set(san.get_values_for_type(x509.DNSName)) | {
        str(ip) for ip in san.get_values_for_type(x509.IPAddress)
    }


def test_startup_generates_self_signed_pair_naming_configured_sans(tmp_path):
    tls_dir = tmp_path / "tls"
    tls_dir.mkdir()

    message = tls.ensure_certificate(tls_dir, SANS, now=NOW)

    cert = load_cert(tls_dir / "cert.pem")
    assert cert_names(cert) == set(SANS)
    assert cert.not_valid_after_utc - cert.not_valid_before_utc >= timedelta(days=825)
    assert cert.not_valid_after_utc <= NOW + timedelta(days=825)
    assert (tls_dir / "key.pem").stat().st_mode & 0o077 == 0
    assert "self-signed" in message and "books.lan" in message


def test_startup_never_overwrites_an_existing_pair(tmp_path):
    cert_pem, key_pem = make_pair(["books"])
    tls_dir = tmp_path / "tls"
    tls_dir.mkdir()
    (tls_dir / "cert.pem").write_bytes(cert_pem)
    (tls_dir / "key.pem").write_bytes(key_pem)

    assert tls.ensure_certificate(tls_dir, SANS, now=NOW) is None
    assert (tls_dir / "cert.pem").read_bytes() == cert_pem
    assert (tls_dir / "key.pem").read_bytes() == key_pem


@pytest.mark.parametrize("present,missing", [("cert.pem", "key.pem"), ("key.pem", "cert.pem")])
def test_startup_fails_when_only_one_file_is_present(tmp_path, present, missing):
    tls_dir = tmp_path / "tls"
    tls_dir.mkdir()
    (tls_dir / present).write_text("x")

    with pytest.raises(tls.CertificateError, match=f"{present}.*{missing}"):
        tls.ensure_certificate(tls_dir, SANS, now=NOW)
    assert not (tls_dir / missing).exists()


def test_default_sans_name_the_container_when_none_are_configured(monkeypatch):
    monkeypatch.setattr(tls.socket, "gethostname", lambda: "c0ffee")
    assert tls.configured_sans("") == ["c0ffee", "localhost", "127.0.0.1", "app"]
    assert tls.configured_sans(" books , 10.0.0.5,,localhost ") == ["books", "10.0.0.5", "localhost"]


def test_install_swaps_in_a_valid_chain_and_reports_it(tmp_path):
    cert_pem, key_pem = make_pair(["books.lan"])
    chain = cert_pem + make_pair(["Some CA"])[0]
    cert_path, key_path = write_pair(tmp_path / "in", chain, key_pem)
    tls_dir = tmp_path / "tls"
    tls_dir.mkdir()
    tls.ensure_certificate(tls_dir, SANS, now=NOW)

    info = tls.install_certificate(tls_dir, cert_path, key_path, SANS, now=NOW)

    assert (tls_dir / "cert.pem").read_bytes() == chain
    assert (tls_dir / "key.pem").read_bytes() == key_pem
    assert info.names == ["books.lan"]
    assert info.not_after == NOW + timedelta(days=90)
    pair = (tls_dir / "current").resolve()
    assert sorted(path.name for path in pair.iterdir()) == ["cert.pem", "key.pem"]
    assert tls.serving_pair(tls_dir) == (pair / "cert.pem", pair / "key.pem")


def test_install_swaps_the_pair_in_one_step_and_keeps_the_previous_pair_whole(tmp_path):
    tls_dir = tmp_path / "tls"
    tls_dir.mkdir()
    tls.ensure_certificate(tls_dir, SANS, now=NOW)
    first_cert, first_key = tls.serving_pair(tls_dir)
    old = (first_cert.read_bytes(), first_key.read_bytes())
    cert_pem, key_pem = make_pair(["books"])
    cert_path, key_path = write_pair(tmp_path / "in", cert_pem, key_pem)

    tls.install_certificate(tls_dir, cert_path, key_path, SANS, now=NOW)

    assert (tls_dir / "current").is_symlink()
    assert (tls_dir / "cert.pem").read_bytes() == cert_pem
    assert (tls_dir / "key.pem").read_bytes() == key_pem
    assert (first_cert.read_bytes(), first_key.read_bytes()) == old
    tls.install_self_signed(tls_dir, SANS, now=NOW)
    tls.install_self_signed(tls_dir, SANS, now=NOW)
    assert len([p for p in tls_dir.iterdir() if p.is_dir() and not p.is_symlink()]) == 2
    assert not first_cert.exists()


def test_startup_moves_an_existing_flat_pair_into_the_swappable_layout(tmp_path):
    cert_pem, key_pem = make_pair(["books"])
    tls_dir = tmp_path / "tls"
    tls_dir.mkdir()
    (tls_dir / "cert.pem").write_bytes(cert_pem)
    (tls_dir / "key.pem").write_bytes(key_pem)

    assert tls.ensure_certificate(tls_dir, SANS, now=NOW) is None

    cert, key = tls.serving_pair(tls_dir)
    assert (cert.read_bytes(), key.read_bytes()) == (cert_pem, key_pem)
    assert (tls_dir / "cert.pem").is_symlink() and (tls_dir / "key.pem").is_symlink()
    assert key.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("case,message", [
    ("garbage-cert", "Could not read a PEM certificate from"),
    ("garbage-key", "Could not read a PEM private key from"),
    ("mismatched-key", "does not match"),
    ("expired", "expired on 2026-12-01"),
    ("other-host", "names none of TALLYBADGER_TLS_SANS"),
])
def test_install_rejects_unusable_certificates_and_keeps_the_current_pair(tmp_path, case, message):
    names = ["other.example.com"] if case == "other-host" else ["books"]
    not_after = datetime(2026, 12, 1, tzinfo=timezone.utc) if case == "expired" else NOW + timedelta(days=90)
    cert_pem, key_pem = make_pair(names, not_before=NOW - timedelta(days=400), not_after=not_after)
    if case == "garbage-cert":
        cert_pem = b"not a certificate"
    if case == "garbage-key":
        key_pem = b"not a key"
    if case == "mismatched-key":
        key_pem = make_pair(["books"])[1]
    cert_path, key_path = write_pair(tmp_path / "in", cert_pem, key_pem)
    tls_dir = tmp_path / "tls"
    tls_dir.mkdir()
    tls.ensure_certificate(tls_dir, SANS, now=NOW)
    before = (tls_dir / "cert.pem").read_bytes()

    with pytest.raises(tls.CertificateError, match=message):
        tls.install_certificate(tls_dir, cert_path, key_path, SANS, now=NOW)
    assert (tls_dir / "cert.pem").read_bytes() == before


def test_force_overrides_only_the_san_check(tmp_path):
    tls_dir = tmp_path / "tls"
    tls_dir.mkdir()
    cert_path, key_path = write_pair(tmp_path / "other", *make_pair(["other.example.com"]))
    info = tls.install_certificate(tls_dir, cert_path, key_path, SANS, now=NOW, force=True)
    assert info.names == ["other.example.com"]

    expired = make_pair(["other.example.com"], not_before=NOW - timedelta(days=9),
                        not_after=NOW - timedelta(days=1))
    cert_path, key_path = write_pair(tmp_path / "expired", *expired)
    with pytest.raises(tls.CertificateError, match="expired"):
        tls.install_certificate(tls_dir, cert_path, key_path, SANS, now=NOW, force=True)


def test_install_self_signed_replaces_the_pair_with_a_fresh_one(tmp_path):
    tls_dir = tmp_path / "tls"
    tls_dir.mkdir()
    cert_path, key_path = write_pair(tmp_path / "in", *make_pair(["books"]))
    tls.install_certificate(tls_dir, cert_path, key_path, SANS, now=NOW)

    info = tls.install_self_signed(tls_dir, SANS, now=NOW)

    assert info.names == SANS
    assert cert_names(load_cert(tls_dir / "cert.pem")) == set(SANS)
    assert (tls_dir / "key.pem").read_bytes() != key_path.read_bytes()


def test_describe_shows_expiry_hashes_and_warns_within_30_days(tmp_path):
    tls_dir = tmp_path / "tls"
    tls_dir.mkdir()
    cert_pem, key_pem = make_pair(["books"], not_after=NOW + timedelta(days=45))
    (tls_dir / "cert.pem").write_bytes(cert_pem)
    (tls_dir / "key.pem").write_bytes(key_pem)
    fingerprint = load_cert(tls_dir / "cert.pem").fingerprint(hashes.SHA256()).hex(":").upper()

    lines = tls.describe(tls_dir, now=NOW)
    assert lines == [
        "Certificate expires: 2027-02-15 (in 45 days)",
        f"Certificate SHA-256: {fingerprint}",
        f"Public key SHA-256 (the Companion app pairing code carries this): {tls.leaf_public_key_sha256(tls_dir)}",
    ]

    soon = tls.describe(tls_dir, now=NOW + timedelta(days=16))
    assert soon[-1] == "Warning: the certificate expires in 29 days; renew it with tbad install-cert."
    assert tls.describe(tls_dir, now=NOW + timedelta(days=46))[-1] == (
        "Warning: the certificate expired on 2027-02-15; renew it with tbad install-cert."
    )


@pytest.mark.parametrize("mode,url", [
    ("native", "https://app:8080"), ("proxy", "http://app:8080"), ("off", "http://app:8080"),
])
def test_internal_callers_use_the_scheme_the_app_serves(mode, url):
    assert tls.internal_url("app", mode) == url


@pytest.fixture
def instance_env(monkeypatch, tmp_path):
    monkeypatch.setenv("TALLYBADGER_TLS_DIR", str(tmp_path / "tls"))
    monkeypatch.setenv("TALLYBADGER_TLS_SANS", ",".join(SANS))
    (tmp_path / "tls").mkdir()
    return tmp_path / "tls"


def test_cli_install_reports_the_installed_certificate(instance_env, tmp_path, capsys):
    cert_path, key_path = write_pair(tmp_path / "in", *make_pair(["books.lan"],
                                     not_after=datetime.now(timezone.utc) + timedelta(days=60)))

    assert tls.main(["install", str(cert_path), str(key_path)]) == 0

    out = capsys.readouterr().out
    assert "Installed certificate for books.lan, valid until" in out
    assert (instance_env / "cert.pem").read_bytes() == cert_path.read_bytes()


def test_cli_install_rejection_exits_nonzero_with_the_reason(instance_env, tmp_path, capsys):
    cert_path, key_path = write_pair(tmp_path / "in", *make_pair(["other.example.com"],
                                     not_after=datetime.now(timezone.utc) + timedelta(days=60)))

    assert tls.main(["install", str(cert_path), str(key_path)]) == 1
    assert "names none of TALLYBADGER_TLS_SANS" in capsys.readouterr().err
    assert not (instance_env / "cert.pem").exists()

    assert tls.main(["install", "--force", str(cert_path), str(key_path)]) == 0


def test_cli_self_signed_and_describe(instance_env, capsys):
    assert tls.main(["self-signed"]) == 0
    assert "Installed self-signed certificate for books, books.lan" in capsys.readouterr().out

    assert tls.main(["describe"]) == 0
    out = capsys.readouterr().out
    assert "(in 825 days)" in out and "Certificate SHA-256: " in out
    assert "Public key SHA-256 (the Companion app pairing code carries this): " in out


def test_leaf_public_key_sha256_is_lowercase_hex_of_the_first_certificates_spki(tmp_path):
    cert_pem, _ = make_pair(["books"])
    (tmp_path / "cert.pem").write_bytes(cert_pem)

    spki = load_cert(tmp_path / "cert.pem").public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    expected = hashlib.sha256(spki).hexdigest()
    assert tls.leaf_public_key_sha256(tmp_path) == expected
    assert len(expected) == 64 and expected == expected.lower()


def test_leaf_public_key_sha256_is_none_without_a_readable_certificate(tmp_path):
    assert tls.leaf_public_key_sha256(tmp_path) is None
    (tmp_path / "cert.pem").write_text("not a certificate")
    assert tls.leaf_public_key_sha256(tmp_path) is None
