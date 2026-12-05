"""HTTPS for deployed Instances: certificate checks, self-signed generation and serving (ADR-0004)."""

from __future__ import annotations

import argparse
import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import ipaddress
import os
from pathlib import Path
import shutil
import socket
import ssl
import sys
import tempfile

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

TLS_DIR = Path("/app/tls")
CERT_NAME = "cert.pem"
KEY_NAME = "key.pem"
CURRENT_NAME = "current"
PAIR_PREFIX = "pair-"
CONTAINER_PORT = 8080
SELF_SIGNED_DAYS = 825
EXPIRY_WARNING_DAYS = 30
FIXED_SANS = ("localhost", "127.0.0.1", "app")


class CertificateError(Exception):
    """Raised when a certificate or key cannot be used to serve HTTPS."""


@dataclass(frozen=True)
class CertificateInfo:
    names: list[str]
    not_after: datetime
    fingerprint: str


def configured_sans(raw: str) -> list[str]:
    """Parse comma-separated TALLYBADGER_TLS_SANS; default to the container's own names."""
    names = [name.strip() for name in raw.split(",") if name.strip()]
    return names or [socket.gethostname(), *FIXED_SANS]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _day(moment: datetime) -> str:
    return moment.date().isoformat()


def _general_name(name: str) -> x509.GeneralName:
    try:
        return x509.IPAddress(ipaddress.ip_address(name))
    except ValueError:
        return x509.DNSName(name)


def _names(cert: x509.Certificate) -> list[str]:
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return []
    names: list[str] = []
    for entry in san:
        if isinstance(entry, x509.DNSName):
            names.append(entry.value)
        elif isinstance(entry, x509.IPAddress):
            names.append(str(entry.value))
    return names


def _info(cert: x509.Certificate) -> CertificateInfo:
    return CertificateInfo(
        names=_names(cert),
        not_after=cert.not_valid_after_utc,
        fingerprint=cert.fingerprint(hashes.SHA256()).hex(":").upper(),
    )


def _matches(cert_name: str, configured: str) -> bool:
    try:
        return ipaddress.ip_address(cert_name) == ipaddress.ip_address(configured)
    except ValueError:
        pass
    cert_name, configured = cert_name.lower().rstrip("."), configured.lower().rstrip(".")
    if cert_name.startswith("*."):
        head, _, rest = configured.partition(".")
        return bool(head) and rest == cert_name[2:]
    return cert_name == configured


def generate_self_signed(sans: list[str], *, now: datetime | None = None) -> tuple[bytes, bytes]:
    """Return (cert PEM, key PEM) for a self-signed server certificate naming sans."""
    moment = now or _now()
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, sans[0][:64])])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(moment - timedelta(minutes=5))
        .not_valid_after(moment + timedelta(days=SELF_SIGNED_DAYS))
        .add_extension(x509.SubjectAlternativeName([_general_name(n) for n in sans]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    )
    return cert.public_bytes(serialization.Encoding.PEM), key_pem


def verify_certificate(
    cert_path: Path, key_path: Path, sans: list[str], *, now: datetime | None = None, force: bool = False,
) -> CertificateInfo:
    """Check that the pair can serve HTTPS for this Instance; raise CertificateError if not."""
    try:
        chain = x509.load_pem_x509_certificates(cert_path.read_bytes())
    except (OSError, ValueError) as exc:
        raise CertificateError(f"Could not read a PEM certificate from {cert_path}: {exc}") from exc
    try:
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    except (OSError, ValueError, TypeError) as exc:
        raise CertificateError(f"Could not read a PEM private key from {key_path}: {exc}") from exc
    leaf = chain[0]
    if key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo,
    ) != leaf.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo,
    ):
        raise CertificateError(f"The private key in {key_path} does not match the certificate in {cert_path}.")
    info = _info(leaf)
    if info.not_after <= (now or _now()):
        raise CertificateError(f"The certificate in {cert_path} expired on {_day(info.not_after)}.")
    if not force and not any(_matches(name, wanted) for name in info.names for wanted in sans):
        raise CertificateError(
            f"The certificate in {cert_path} names none of TALLYBADGER_TLS_SANS ({', '.join(sans)}); "
            f"it names {', '.join(info.names) or 'nothing'}. Use --force to install it anyway."
        )
    return info


def _write(path: Path, data: bytes, mode: int, owner: os.stat_result) -> None:
    staged = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(staged, mode)
        if os.geteuid() == 0:
            os.chown(staged, owner.st_uid, owner.st_gid)
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def _own(path: Path, owner: os.stat_result) -> None:
    if os.geteuid() == 0:
        os.chown(path, owner.st_uid, owner.st_gid, follow_symlinks=False)


def _link(path: Path, target: str, owner: os.stat_result) -> None:
    """Point the symlink ``path`` at ``target`` in one rename."""
    staged = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    staged.unlink(missing_ok=True)
    try:
        os.symlink(target, staged)
        _own(staged, owner)
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def _store(tls_dir: Path, cert_pem: bytes, key_pem: bytes) -> None:
    """Write the pair into a new directory, then swap the ``current`` symlink to it atomically.

    ``cert.pem`` and ``key.pem`` are symlinks through ``current``; the previous pair is kept
    so a reader that resolved ``current`` just before the swap still reads a whole pair.
    """
    owner = tls_dir.stat()
    current = tls_dir / CURRENT_NAME
    previous = os.readlink(current) if current.is_symlink() else None
    pair = Path(tempfile.mkdtemp(prefix=PAIR_PREFIX, dir=tls_dir))
    os.chmod(pair, 0o755)
    _own(pair, owner)
    _write(pair / KEY_NAME, key_pem, 0o600, owner)
    _write(pair / CERT_NAME, cert_pem, 0o644, owner)
    _link(current, pair.name, owner)
    for name in (CERT_NAME, KEY_NAME):
        path, target = tls_dir / name, f"{CURRENT_NAME}/{name}"
        if not (path.is_symlink() and os.readlink(path) == target):
            _link(path, target, owner)
    for stale in tls_dir.glob(f"{PAIR_PREFIX}*"):
        if stale.name not in (pair.name, previous) and stale.is_dir() and not stale.is_symlink():
            shutil.rmtree(stale)


def serving_pair(tls_dir: Path) -> tuple[Path, Path]:
    """The certificate and key to serve, resolved once so both come from the same pair."""
    pair = (tls_dir / CURRENT_NAME).resolve(strict=True)
    return pair / CERT_NAME, pair / KEY_NAME


def ensure_certificate(tls_dir: Path, sans: list[str], *, now: datetime | None = None) -> str | None:
    """Generate a self-signed pair when both files are missing; return a message if one was made.

    A pair stored as plain ``cert.pem`` and ``key.pem`` (before atomic swaps) moves into the
    swappable layout unchanged.
    """
    if (tls_dir / CURRENT_NAME).is_dir():
        return None
    cert_path, key_path = tls_dir / CERT_NAME, tls_dir / KEY_NAME
    present = [path for path in (cert_path, key_path) if path.exists()]
    if len(present) == 2:
        _store(tls_dir, cert_path.read_bytes(), key_path.read_bytes())
        return None
    if present:
        missing = key_path if present[0] == cert_path else cert_path
        raise CertificateError(
            f"Found {present[0]} but not {missing}. Install both with tbad install-cert, "
            f"or remove {present[0]} to generate a self-signed pair."
        )
    tls_dir.mkdir(parents=True, exist_ok=True)
    _store(tls_dir, *generate_self_signed(sans, now=now))
    info = _info(x509.load_pem_x509_certificate(cert_path.read_bytes()))
    return (
        f"Generated a self-signed certificate for {', '.join(info.names)}, valid until "
        f"{_day(info.not_after)} (SHA-256 {info.fingerprint})."
    )


def install_certificate(
    tls_dir: Path, cert_path: Path, key_path: Path, sans: list[str],
    *, now: datetime | None = None, force: bool = False,
) -> CertificateInfo:
    """Verify the pair, then replace the Instance's certificate and key."""
    info = verify_certificate(cert_path, key_path, sans, now=now, force=force)
    _store(tls_dir, cert_path.read_bytes(), key_path.read_bytes())
    return info


def install_self_signed(tls_dir: Path, sans: list[str], *, now: datetime | None = None) -> CertificateInfo:
    """Replace the Instance's certificate and key with a fresh self-signed pair."""
    cert_pem, key_pem = generate_self_signed(sans, now=now)
    _store(tls_dir, cert_pem, key_pem)
    return _info(x509.load_pem_x509_certificate(cert_pem))


def describe(tls_dir: Path, *, now: datetime | None = None) -> list[str]:
    """Status lines for the Instance's certificate: expiry, certificate and public-key hashes and any renewal warning."""
    moment = now or _now()
    info = _info(x509.load_pem_x509_certificates((tls_dir / CERT_NAME).read_bytes())[0])
    days = (info.not_after.date() - moment.date()).days
    lines = [
        f"Certificate expires: {_day(info.not_after)} (in {days} days)"
        if days >= 0 else f"Certificate expires: {_day(info.not_after)} (expired)",
        f"Certificate SHA-256: {info.fingerprint}",
        f"Public key SHA-256 (the Companion app pairing code carries this): {leaf_public_key_sha256(tls_dir)}",
    ]
    if info.not_after <= moment:
        lines.append(f"Warning: the certificate expired on {_day(info.not_after)}; renew it with tbad install-cert.")
    elif days < EXPIRY_WARNING_DAYS:
        lines.append(f"Warning: the certificate expires in {days} days; renew it with tbad install-cert.")
    return lines


def leaf_public_key_sha256(tls_dir: Path) -> str | None:
    """Lowercase hex SHA-256 of the served leaf's public key (SubjectPublicKeyInfo DER), or None if unreadable.

    This is the hash a paired phone pins (#369, #377). It survives a renewal that keeps the key. Reading the served file keeps it correct
    after ``tbad install-cert`` without any state of its own.
    """
    try:
        leaf = x509.load_pem_x509_certificates((tls_dir / CERT_NAME).read_bytes())[0]
    except (OSError, ValueError, IndexError):
        return None
    spki = leaf.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return hashlib.sha256(spki).hexdigest()


def internal_url(host: str = "127.0.0.1", mode: str | None = None) -> str:
    """URL Compose-network callers use to reach the app container in the given TALLYBADGER_TLS mode."""
    mode = mode or os.environ.get("TALLYBADGER_TLS", "native")
    scheme = "https" if mode == "native" else "http"
    return f"{scheme}://{host}:{CONTAINER_PORT}"


def client_context() -> ssl.SSLContext:
    """TLS client context for internal callers: the Instance's own certificate is not verified."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def main(argv: list[str] | None = None) -> int:
    """`python -m tallybadger.tls`: certificate commands run inside the app image by tbad."""
    from tallybadger.core.config import Settings

    parser = argparse.ArgumentParser(prog="python -m tallybadger.tls")
    commands = parser.add_subparsers(dest="command", required=True)
    install = commands.add_parser("install", help="verify and install a certificate and key")
    install.add_argument("--force", action="store_true", help="skip the TALLYBADGER_TLS_SANS check")
    install.add_argument("cert", type=Path)
    install.add_argument("key", type=Path)
    commands.add_parser("self-signed", help="replace the certificate with a fresh self-signed one")
    commands.add_parser("describe", help="print the certificate's expiry and fingerprint")
    args = parser.parse_args(argv)

    settings = Settings()
    sans = configured_sans(settings.tls_sans)
    try:
        if args.command == "install":
            info = install_certificate(settings.tls_dir, args.cert, args.key, sans, force=args.force)
            print(f"Installed certificate for {', '.join(info.names)}, valid until {_day(info.not_after)}.")
        elif args.command == "self-signed":
            info = install_self_signed(settings.tls_dir, sans)
            print(f"Installed self-signed certificate for {', '.join(info.names)}, "
                  f"valid until {_day(info.not_after)}.")
        else:
            print("\n".join(describe(settings.tls_dir)))
    except (CertificateError, OSError, ValueError) as exc:
        print(f"tbad install-cert: {exc}" if args.command != "describe" else f"Certificate: {exc}",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
