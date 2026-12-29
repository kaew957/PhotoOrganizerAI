"""Security Hardening module for PhotoOrganizerAI (v1.8.0.80).

Zero external dependencies (pure Python stdlib + native Windows DPAPI via ctypes)
so Windows 64-bit, Windows 32-bit Lite, and Android builds stay compact and lightweight:
1. Encrypted Credential Storage (Windows DPAPI / app-private authenticated encryption)
   & Log / Error Redaction (tokens, API keys, Authorization headers).
2. Strict HTTPS + TLS Certificate Verification + Trusted Cloud/Update Domain Allowlist
   + Redirect Guard (blocks redirects to untrusted domains).
3. Image Magic Bytes Validation + Max File Size Guard (DoS / Memory Exhaustion defense)
   + Filename Sanitization & Path Traversal Guard.
4. Constant-time SHA-256 Package Verification & HTTP Security Headers (CSP, nosniff, etc.).
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import os
import re
import secrets
import ssl
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Iterable, Optional, Union

# ---------------------------------------------------------------------------
# 1. Encrypted Credential Storage (Windows DPAPI + Cross-Platform Fallback)
# ---------------------------------------------------------------------------

_DPAPI_PREFIX = "dpapi:"
_ENC1_PREFIX = "enc1:"
_KEY_FILENAME = ".poai_vault.key"


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_uint32),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _dpapi_protect(raw: bytes) -> Optional[bytes]:
    if os.name != "nt":
        return None
    try:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        in_buf = ctypes.create_string_buffer(raw, len(raw))
        in_blob = _DataBlob(len(raw), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
        out_blob = _DataBlob()
        # CRYPTPROTECT_UI_FORBIDDEN = 0x01
        ok = crypt32.CryptProtectData(
            ctypes.byref(in_blob),
            "PhotoOrganizerAI",
            None,
            None,
            None,
            0x01,
            ctypes.byref(out_blob),
        )
        if not ok:
            return None
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            kernel32.LocalFree(out_blob.pbData)
    except Exception:
        return None


def _dpapi_unprotect(enc: bytes) -> Optional[bytes]:
    if os.name != "nt":
        return None
    try:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        in_buf = ctypes.create_string_buffer(enc, len(enc))
        in_blob = _DataBlob(len(enc), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
        out_blob = _DataBlob()
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            0x01,
            ctypes.byref(out_blob),
        )
        if not ok:
            return None
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            kernel32.LocalFree(out_blob.pbData)
    except Exception:
        return None


def _get_or_create_local_vault_key(key_dir: Optional[Path] = None) -> bytes:
    """Load or generate a 32-byte app-private key with strict 0o600 permissions."""
    if key_dir is None:
        import config
        key_dir = Path(config.BASE_DIR) / "_app_profile"
    key_dir = Path(key_dir)
    key_dir.mkdir(parents=True, exist_ok=True)
    key_path = key_dir / _KEY_FILENAME
    if key_path.is_file():
        try:
            raw = key_path.read_bytes()
            if len(raw) >= 32:
                return raw[:32]
        except OSError:
            pass
    key = secrets.token_bytes(32)
    try:
        key_path.write_bytes(key)
        if os.name != "nt":
            os.chmod(key_path, 0o600)
    except OSError:
        pass
    return key


def _xor_keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    """Derive a deterministic SHA-256 CTR keystream for pure-stdlib authenticated encryption."""
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hashlib.sha256(key + nonce + counter.to_bytes(4, "big")).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def protect_secret(plaintext: str, key_dir: Optional[Path] = None) -> str:
    """Encrypt a secret string using Windows DPAPI (on Windows) or HMAC-authenticated vault key."""
    text = (plaintext or "").strip()
    if not text:
        return ""
    if text.startswith((_DPAPI_PREFIX, _ENC1_PREFIX)):
        return text
    raw = text.encode("utf-8")
    dpapi_blob = _dpapi_protect(raw)
    if dpapi_blob is not None:
        return _DPAPI_PREFIX + base64.b64encode(dpapi_blob).decode("ascii")

    # Cross-platform authenticated encryption (nonce + ciphertext + HMAC-SHA256 tag)
    key = _get_or_create_local_vault_key(key_dir=key_dir)
    nonce = secrets.token_bytes(16)
    stream = _xor_keystream(key, nonce, len(raw))
    ct = bytes(a ^ b for a, b in zip(raw, stream))
    tag = hmac.new(key, nonce + ct, hashlib.sha256).digest()
    return _ENC1_PREFIX + base64.b64encode(nonce + tag + ct).decode("ascii")


def unprotect_secret(stored: str, key_dir: Optional[Path] = None) -> str:
    """Decrypt a secret previously protected by protect_secret() (or pass through legacy plaintext)."""
    val = (stored or "").strip()
    if not val:
        return ""
    if val.startswith(_DPAPI_PREFIX):
        try:
            blob = base64.b64decode(val[len(_DPAPI_PREFIX):].encode("ascii"))
            raw = _dpapi_unprotect(blob)
            return raw.decode("utf-8") if raw is not None else ""
        except Exception:
            return ""
    if val.startswith(_ENC1_PREFIX):
        try:
            payload = base64.b64decode(val[len(_ENC1_PREFIX):].encode("ascii"))
            if len(payload) < 48:
                return ""
            nonce = payload[:16]
            tag = payload[16:48]
            ct = payload[48:]
            key = _get_or_create_local_vault_key(key_dir=key_dir)
            expected = hmac.new(key, nonce + ct, hashlib.sha256).digest()
            if not hmac.compare_digest(tag, expected):
                return ""
            stream = _xor_keystream(key, nonce, len(ct))
            raw = bytes(a ^ b for a, b in zip(ct, stream))
            return raw.decode("utf-8")
        except Exception:
            return ""
    # Legacy plain-text value (returned as-is for migration on next save)
    return val


def is_protected_secret(stored: str) -> bool:
    """Return True if value is stored in encrypted form (never plain text)."""
    val = (stored or "").strip()
    return val.startswith((_DPAPI_PREFIX, _ENC1_PREFIX))


# ---------------------------------------------------------------------------
# 2. Log & Error Redaction (Tokens, API Keys, Authorization Headers)
# ---------------------------------------------------------------------------

_REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Authorization headers (Bearer / Basic / Token)
    (
        re.compile(r"(?i)(authorization\s*[:=]\s*(?:bearer|basic|token)\s+)([^\s\"',;\}]+)"),
        r"\1[REDACTED]",
    ),
    (
        re.compile(r"(?i)\b(bearer\s+)([A-Za-z0-9\-._~+/]+=*)"),
        r"\1[REDACTED]",
    ),
    # Well-known token prefixes (GitHub, Google OAuth, JWT)
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{12,}\b"), "[REDACTED]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{16,}\b"), "[REDACTED]"),
    (re.compile(r"\bGOCSPX-[A-Za-z0-9_\-]{10,}\b"), "[REDACTED]"),
    (re.compile(r"\bya29\.[A-Za-z0-9_\-\.]{16,}\b"), "[REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{8,}\b"), "[REDACTED]"),
    # JSON / key=value / query string secrets
    (
        re.compile(
            r'(?i)(["\']?(?:access_token|refresh_token|id_token|auth_token|client_secret|'
            r'api_key|apikey|x-api-key|session_token|password|passwd|secret_key)["\']?\s*[:=]\s*["\']?)([^"\'\s,&\}]+)'
        ),
        r"\1[REDACTED]",
    ),
)


def redact_secrets(text: object) -> str:
    """Mask tokens, API keys, passwords, and Authorization headers from logs and error strings."""
    s = str(text if text is not None else "")
    if not s:
        return ""
    for pat, repl in _REDACT_PATTERNS:
        s = pat.sub(repl, s)
    return s


# ---------------------------------------------------------------------------
# 3. Strict HTTPS, TLS Verification & Trusted Cloud/Update Domain Allowlist
# ---------------------------------------------------------------------------

ALLOWED_CLOUD_DOMAINS: frozenset[str] = frozenset({
    # Google Cloud / Photos / Drive / OAuth
    "googleapis.com",
    "googleusercontent.com",
    "photos.google.com",
    "accounts.google.com",
    "drive.google.com",
    "takeout.google.com",
    "storage.googleapis.com",
    # Apple / iCloud
    "icloud.com",
    "icloud-content.com",
    "apple.com",
    # GitHub Releases / Updates
    "github.com",
    "api.github.com",
    "objects.githubusercontent.com",
    "raw.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "codeload.github.com",
    # Official rclone binary downloads
    "downloads.rclone.org",
    "rclone.org",
    # Additional supported rclone cloud providers
    "onedrive.live.com",
    "graph.microsoft.com",
    "login.microsoftonline.com",
    "dropbox.com",
    "dropboxapi.com",
    "pcloud.com",
    "box.com",
})


class SecurityPolicyError(ValueError):
    """Raised when a URL, redirect, file, or integrity check violates security policy."""


def build_strict_ssl_context() -> ssl.SSLContext:
    """Return a strict TLS context enforcing hostname checks and CA certificate verification."""
    try:
        import certifi  # type: ignore[import-not-found]
        ctx = ssl.create_default_context(cafile=certifi.where())
    except Exception:
        ctx = ssl.create_default_context()
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    if hasattr(ssl, "TLSVersion"):
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def _host_matches_allowlist(host: str, allowlist: Iterable[str]) -> bool:
    h = (host or "").strip().lower().rstrip(".")
    if not h or "@" in h or "/" in h or "\\" in h:
        return False
    for domain in allowlist:
        d = domain.strip().lower().rstrip(".")
        if not d:
            continue
        if h == d or h.endswith("." + d):
            return True
    return False


def is_allowed_cloud_url(
    url: str,
    extra_allowed_domains: Optional[Iterable[str]] = None,
) -> bool:
    """Return True iff url uses HTTPS and points to a trusted cloud/update domain."""
    try:
        validate_trusted_https_url(url, extra_allowed_domains=extra_allowed_domains)
        return True
    except SecurityPolicyError:
        return False


def validate_trusted_https_url(
    url: str,
    extra_allowed_domains: Optional[Iterable[str]] = None,
) -> str:
    """Validate that url is strict HTTPS with an allowlisted hostname (no userinfo spoofing)."""
    raw = (url or "").strip()
    if not raw:
        raise SecurityPolicyError("URL ว่างเปล่า (Empty URL blocked)")
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme.lower() != "https":
        raise SecurityPolicyError(f"บล็อกการเชื่อมต่อที่ไม่ใช่ HTTPS เพื่อความปลอดภัย: {parsed.scheme or 'none'}")
    if parsed.username or parsed.password:
        raise SecurityPolicyError("บล็อก URL ที่มีข้อมูลรับรองฝังอยู่ (embedded credentials not allowed)")
    host = (parsed.hostname or "").strip().lower()
    allowed = set(ALLOWED_CLOUD_DOMAINS)
    if extra_allowed_domains:
        allowed.update(d.strip().lower() for d in extra_allowed_domains if d and d.strip())
    if not _host_matches_allowlist(host, allowed):
        raise SecurityPolicyError(f"บล็อกโดเมนที่ไม่ได้รับอนุญาตเพื่อความปลอดภัย: {host or 'unknown'}")
    return raw


class StrictDomainRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Rejects any HTTP redirect whose target violates HTTPS + Trusted Domain Allowlist."""

    def __init__(self, extra_allowed_domains: Optional[Iterable[str]] = None) -> None:
        super().__init__()
        self._extra_allowed_domains = tuple(extra_allowed_domains or ())

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        validate_trusted_https_url(resolved, extra_allowed_domains=self._extra_allowed_domains)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def secure_urlopen(
    url_or_req: Union[str, urllib.request.Request],
    *,
    headers: Optional[dict[str, str]] = None,
    timeout: float = 30.0,
    context: Optional[ssl.SSLContext] = None,
    extra_allowed_domains: Optional[Iterable[str]] = None,
):
    """Open an HTTPS URL with strict TLS verification, domain allowlist, and redirect guard."""
    if isinstance(url_or_req, urllib.request.Request):
        req = url_or_req
        validate_trusted_https_url(req.full_url, extra_allowed_domains=extra_allowed_domains)
    else:
        validated = validate_trusted_https_url(str(url_or_req), extra_allowed_domains=extra_allowed_domains)
        req = urllib.request.Request(validated, headers=headers or {})

    ssl_ctx = context or build_strict_ssl_context()
    opener = urllib.request.build_opener(
        StrictDomainRedirectHandler(extra_allowed_domains=extra_allowed_domains),
        urllib.request.HTTPSHandler(context=ssl_ctx),
    )
    return opener.open(req, timeout=timeout)


# ---------------------------------------------------------------------------
# 4. Magic Bytes Image Validation, Max File Size & Path Traversal Guard
# ---------------------------------------------------------------------------

MAX_IMAGE_FILE_BYTES: int = 100 * 1024 * 1024  # 100 MB hard cap per image (DoS/OOM guard)

_HEIF_BRANDS = frozenset({
    b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs",
    b"mif1", b"msf1", b"avif", b"avis",
})

_WINDOWS_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})


def detect_image_format_from_magic(header: bytes) -> Optional[str]:
    """Inspect file header magic bytes and return image format name, or None if not a valid image."""
    if not header or len(header) < 4:
        return None
    if header[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if header[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "webp"
    if header[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if header[:2] == b"BM":
        return "bmp"
    # HEIC / HEIF / AVIF / Canon CR3 (ISO Base Media File Format)
    if len(header) >= 12 and header[4:8] == b"ftyp":
        brand = header[8:12].lower()
        if brand in _HEIF_BRANDS:
            return "avif" if brand in (b"avif", b"avis") else "heic"
        if brand == b"crx ":
            return "raw"
    # TIFF and TIFF-based RAW formats (CR2, NEF, ARW, DNG, SRW)
    if header[:4] in (b"II*\x00", b"MM\x00*"):
        return "tiff_or_raw"
    # Olympus ORF / Panasonic RW2 / Fujifilm RAF
    if header[:4] in (b"IIRO", b"IIU\x00") or header[:15] == b"FUJIFILMCCD-RAW":
        return "raw"
    # JPEG XL
    if header[:2] == b"\xff\x0a" or header[:12] == b"\x00\x00\x00\x0cJXL \r\n\x87\n":
        return "jxl"
    return None


def validate_image_bytes(
    data: bytes,
    max_size_bytes: int = MAX_IMAGE_FILE_BYTES,
) -> tuple[bool, Optional[str], str]:
    """Validate raw image payload size and magic bytes before importing/processing."""
    if not data:
        return False, None, "ไฟล์ว่างเปล่า (0 bytes)"
    if len(data) > max_size_bytes:
        max_mb = max_size_bytes / (1024 * 1024)
        return False, None, f"ไฟล์มีขนาดใหญ่เกินขีดจำกัดความปลอดภัย ({max_mb:.0f} MB)"
    fmt = detect_image_format_from_magic(data[:32])
    if fmt is None:
        return False, None, "โครงสร้างไฟล์ (Magic Bytes) ไม่ใช่ไฟล์รูปภาพที่รองรับ — บล็อกเพื่อความปลอดภัย"
    return True, fmt, "ok"


def validate_image_file(
    path: Union[Path, str],
    max_size_bytes: int = MAX_IMAGE_FILE_BYTES,
) -> tuple[bool, Optional[str], str]:
    """Validate an image file on disk by checking size cap and Magic Bytes header."""
    p = Path(path)
    try:
        if not p.is_file() or p.is_symlink():
            return False, None, "ไม่พบไฟล์หรือเป็น symlink ที่ไม่อนุญาต"
        size = p.stat().st_size
        if size <= 0:
            return False, None, "ไฟล์ว่างเปล่า (0 bytes)"
        if size > max_size_bytes:
            max_mb = max_size_bytes / (1024 * 1024)
            return False, None, f"ไฟล์มีขนาดใหญ่เกินขีดจำกัดความปลอดภัย ({max_mb:.0f} MB)"
        with p.open("rb") as fh:
            header = fh.read(32)
    except OSError as exc:
        return False, None, f"ไม่สามารถอ่านไฟล์ได้: {redact_secrets(exc)}"
    fmt = detect_image_format_from_magic(header)
    if fmt is None:
        return False, None, "โครงสร้างไฟล์ (Magic Bytes) ไม่ใช่ไฟล์รูปภาพที่รองรับ — บล็อกเพื่อความปลอดภัย"
    return True, fmt, "ok"


def sanitize_filename(filename: str, default: str = "photo.jpg", max_len: int = 120) -> str:
    """Clean untrusted filename to prevent path traversal, null bytes, and OS reserved names."""
    raw = str(filename or "").replace("\x00", "").strip()
    # Take only the final path segment across both POSIX and Windows separators
    raw = raw.replace("\\", "/").split("/")[-1].strip()
    # Remove control characters and path/shell unsafe characters
    cleaned = re.sub(r"[^A-Za-z0-9\u0E00-\u0E7F._ -]", "_", raw)
    # Collapse traversal dot sequences and strip leading/trailing dots & spaces
    cleaned = re.sub(r"\.{2,}", ".", cleaned).strip(" .")
    if not cleaned or cleaned in (".", ".."):
        return default
    stem = Path(cleaned).stem.upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        cleaned = f"file_{cleaned}"
    if len(cleaned) > max_len:
        p = Path(cleaned)
        suf = p.suffix[:12]
        cleaned = p.stem[: max(1, max_len - len(suf))] + suf
    return cleaned


def safe_join_within(base_dir: Union[Path, str], *parts: str) -> Path:
    """Safely join path segments under base_dir, raising SecurityPolicyError on traversal escape."""
    base = Path(base_dir).resolve()
    candidate = base
    for part in parts:
        raw_part = str(part or "").replace("\x00", "")
        if not raw_part:
            continue
        # Reject absolute paths or drive-letter prefixes immediately
        if raw_part.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", raw_part):
            raise SecurityPolicyError(f"Path traversal blocked (absolute path): {part}")
        seg_parts = [s for s in raw_part.replace("\\", "/").split("/") if s]
        if any(s in (".", "..") for s in seg_parts):
            raise SecurityPolicyError(f"Path traversal blocked (.. segment): {part}")
        for seg in seg_parts:
            candidate = candidate / seg
    resolved = candidate.resolve()
    try:
        resolved.relative_to(base)
    except ValueError as exc:
        raise SecurityPolicyError(f"Path traversal blocked (escaped base dir): {candidate}") from exc
    return resolved


# ---------------------------------------------------------------------------
# 5. SHA-256 Package Integrity Verification & HTTP Security Headers
# ---------------------------------------------------------------------------

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def compute_sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().lower()


def compute_sha256_file(path: Union[Path, str]) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while True:
            chunk = fh.read(262144)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def verify_sha256(
    data_or_path: Union[bytes, Path, str],
    expected_sha256: str,
    *,
    require_expected: bool = True,
) -> tuple[bool, str, str]:
    """Verify SHA-256 digest in constant time. Returns (ok, actual_sha256, message)."""
    expected = (expected_sha256 or "").strip().lower()
    if isinstance(data_or_path, (bytes, bytearray)):
        actual = compute_sha256_bytes(bytes(data_or_path))
    else:
        actual = compute_sha256_file(data_or_path)

    if not expected:
        if require_expected:
            return False, actual, "ไม่พบค่า SHA-256 อ้างอิงใน update.json — บล็อกการติดตั้งเพื่อความปลอดภัย"
        return True, actual, "ok"
    if not _SHA256_HEX_RE.match(expected):
        return False, actual, "รูปแบบค่า SHA-256 อ้างอิงไม่ถูกต้อง — บล็อกการติดตั้งเพื่อความปลอดภัย"
    if not hmac.compare_digest(actual, expected):
        return (
            False,
            actual,
            f"ค่า SHA-256 ของไฟล์อัปเดตไม่ตรงกับ update.json (expected {expected[:12]}..., got {actual[:12]}...)",
        )
    return True, actual, "SHA-256 verified"


# ---------------------------------------------------------------------------
# 6. SSRF Guard for Remote Pull & Local Path Browse/Open Restrictions
# ---------------------------------------------------------------------------

_BLOCKED_METADATA_HOSTS: frozenset[str] = frozenset({
    "localhost",
    "localhost.localdomain",
    "metadata",
    "metadata.google.internal",
    "metadata.goog",
    "169.254.169.254",
    "169.254.170.2",
    "100.100.100.200",
    "fd00:ec2::254",
})


def _is_ssrf_blocked_ip(ip_str: str) -> bool:
    import ipaddress

    try:
        ip = ipaddress.ip_address(ip_str.split("%", 1)[0])
    except ValueError:
        return True
    if ip.is_loopback or ip.is_unspecified or ip.is_link_local or ip.is_multicast:
        return True
    if ip_str in ("169.254.169.254", "169.254.170.2", "100.100.100.200"):
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return _is_ssrf_blocked_ip(str(ip.ipv4_mapped))
    return False


def validate_remote_pull_url(url: str, *, resolve_dns: bool = True) -> str:
    """Validate a PC/Mac/NAS WebDAV/HTTP pull URL against SSRF (blocks loopback, link-local, cloud metadata)."""
    import socket

    raw = str(url or "").strip()
    if not raw:
        raise SecurityPolicyError("URL ว่างเปล่า (Empty URL blocked)")
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme.lower() not in ("http", "https"):
        raise SecurityPolicyError(f"รองรับเฉพาะ http:// หรือ https:// เท่านั้น: {parsed.scheme or 'none'}")
    if parsed.username or parsed.password:
        raise SecurityPolicyError("บล็อก URL ที่มีข้อมูลรับรองฝังอยู่เพื่อความปลอดภัย (embedded credentials blocked)")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise SecurityPolicyError("ไม่พบชื่อโฮสต์ใน URL (Missing host)")
    if host in _BLOCKED_METADATA_HOSTS or host.endswith(".internal") or host.endswith(".localhost"):
        raise SecurityPolicyError(f"บล็อกโฮสต์ภายใน/metadata เพื่อป้องกัน SSRF: {host}")

    import ipaddress
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None
    if ip_obj is not None:
        if _is_ssrf_blocked_ip(host):
            raise SecurityPolicyError(f"บล็อก IP ที่ไม่อนุญาต (loopback/link-local/metadata) เพื่อป้องกัน SSRF: {host}")
        return raw

    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme.lower() == "https" else 80), type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise SecurityPolicyError(f"ไม่สามารถระบุที่อยู่โฮสต์ {host}: {exc}") from exc
        for info in infos:
            ip_cand = info[4][0]
            if _is_ssrf_blocked_ip(ip_cand):
                raise SecurityPolicyError(f"บล็อกโฮสต์ {host} ที่ชี้ไปยัง IP ภายใน/metadata ({ip_cand}) เพื่อป้องกัน SSRF")
    return raw


_SYSTEM_PATH_PREFIXES_WIN = (
    "c:\\windows",
    "c:\\program files",
    "c:\\program files (x86)",
    "c:\\programdata",
    "c:\\recovery",
    "c:\\system volume information",
)
_SYSTEM_PATH_PREFIXES_POSIX = (
    "/etc",
    "/proc",
    "/sys",
    "/dev",
    "/bin",
    "/sbin",
    "/usr/bin",
    "/usr/sbin",
    "/boot",
    "/root",
    "/var/run",
    "/private/etc",
    "/private/var",
    "/system",
    "/data/system",
    "/data/data",
    "/vendor",
)
_SENSITIVE_DIR_SEGMENTS: frozenset[str] = frozenset({
    ".ssh",
    ".gnupg",
    ".aws",
    ".kube",
    ".docker",
    ".git",
})


def is_safe_local_browse_path(path: Union[Path, str], extra_allowed_roots: Optional[Iterable[Union[Path, str]]] = None) -> bool:
    """Return True if path is a safe non-system, non-symlink-escape local filesystem path."""
    raw = str(path or "").strip()
    if not raw or "\x00" in raw:
        return False
    if raw.startswith("\\\\") or re.match(r"^[a-zA-Z]{2,}:", raw):
        # Reject UNC network paths and URI schemes (allow single-letter Windows drive like C:\)
        return False
    p = Path(raw)
    try:
        if p.is_symlink():
            return False
        for parent in p.parents:
            if parent.is_symlink():
                return False
    except OSError:
        return False

    try:
        resolved = p.resolve(strict=False)
    except OSError:
        return False

    parts_low = {seg.lower() for seg in resolved.parts}
    if parts_low & _SENSITIVE_DIR_SEGMENTS:
        return False
    if resolved.name.lower() == ".poai_vault.key":
        return False

    res_str = str(resolved)
    res_low = res_str.lower()
    if os.name == "nt":
        norm_win = res_low.replace("/", "\\")
        for pref in _SYSTEM_PATH_PREFIXES_WIN:
            if norm_win == pref or norm_win.startswith(pref + "\\"):
                return False
    else:
        for pref in _SYSTEM_PATH_PREFIXES_POSIX:
            if res_low == pref or res_low.startswith(pref + "/"):
                return False

    if extra_allowed_roots is not None:
        for root in extra_allowed_roots:
            try:
                r_res = Path(root).resolve(strict=False)
                if resolved == r_res or str(resolved).startswith(str(r_res) + os.sep):
                    return True
            except OSError:
                continue
        return False

    return True


SECURITY_HTTP_HEADERS: dict[str, str] = {
    "Content-Security-Policy": (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; "
        "font-src 'self' data:; "
        "connect-src 'self'; "
        "media-src 'self' blob: data:; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}
