"""Verified, consent-based updates of Gaston's manifest-owned workspace toolkit.

Source: an explicitly trusted GitHub repository, configured per workspace
with ``dev update --set-repo OWNER/REPO``. Only a GitHub-verified, signed,
annotated release tag is accepted. Official Gaston releases must additionally
be signed by a release key listed in TRUSTED_RELEASE_KEYS, checked locally.
The GitHub-provided commit archive is pinned to that tag's commit SHA; no
manually assembled release ZIP is necessary.

No application files, provider credentials, .git repository or local Gaston state
are included in an update. Keep a recovery snapshot and journal any activation.
"""
from __future__ import annotations

import argparse
import base64
import binascii
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, HTTPRedirectHandler, build_opener, urlopen
import zipfile

VERSION = re.compile(r'^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$')
REPOSITORY = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$')
SHA = re.compile(r'^[a-f0-9]{40}$', re.IGNORECASE)
MANIFEST = '.agentic/manifest.json'
CACHE_SECONDS = 24 * 3600
ERROR_RETRY_SECONDS = 60 * 60
MAX_JSON = 1024 * 1024
MAX_ARCHIVE = 40 * 1024 * 1024
MAX_UNPACKED = 80 * 1024 * 1024
AGENT = 'Gaston-Agentic-updater/1.5.5'
OFFICIAL_REPOSITORY = 'GAUSST/gaston-agentic'

# Ed25519 keys allowed to sign official releases: OpenPGP fingerprint of the
# signing key -> its creation time and raw public key. GitHub marks a tag as
# verified for any key registered to any account, so that alone does not prove
# who published it. An installed client only knows the keys it shipped with:
# add a replacement here in a release signed by an existing key, and start
# signing with it in a later release. See docs/UPDATES.md, "Release keys".
TRUSTED_RELEASE_KEYS = {
    '64521aefe2c2698ce53e69c38e74493e8f537ff8': {
        'created': 1795469122,
        'public_key': '4d31846d3fc59d89292c305417842054a92ce0454d347ec8191a2812a265a270',
    },
}


class UpdateError(RuntimeError):
    pass


def version(value: str) -> tuple[int, int, int]:
    match = VERSION.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise UpdateError('Expected a stable vMAJOR.MINOR.PATCH release tag')
    return tuple(map(int, match.groups()))


def store(root: Path) -> Path:
    from evolution import safe
    folder = safe(Path(root).resolve(), '.agentic/local/update')
    if folder.exists() and not folder.is_dir():
        raise UpdateError('Unsafe local update folder')
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    return folder


def _read_json(path: Path) -> dict:
    if path.is_symlink() or any(p.is_symlink() for p in path.parents) or not path.is_file():
        raise UpdateError('Missing or linked update metadata')
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise UpdateError(f'Invalid update metadata at {path.name}: {exc}') from exc
    if not isinstance(data, dict):
        raise UpdateError('Expected JSON object in update metadata')
    return data


def _atomic(path: Path, data: bytes):
    if path.is_symlink() or any(p.is_symlink() for p in path.parents):
        raise UpdateError('Refusing linked update target')
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.gaston-update-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(name, 0o600 if path.name.endswith('.json') and 'local' in path.parts else 0o644)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _put_json(path: Path, data: dict):
    _atomic(path, (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode())


def configured_repository(root: Path) -> str | None:
    path = store(root) / 'channel.json'
    if not path.exists():
        return None
    repository = _read_json(path).get('repository')
    if not isinstance(repository, str) or not REPOSITORY.fullmatch(repository) or '..' in repository:
        raise UpdateError('Invalid configured GitHub repository')
    return repository


def set_repository(root: Path, repository: str, *, confirm=input, display=print) -> None:
    if not REPOSITORY.fullmatch(repository) or '..' in repository:
        raise UpdateError('Repository must be in OWNER/REPO format')
    saved = configured_repository(root)
    if saved == repository:
        display(f'Gaston update source already set to {repository}')
        return
    display('This GitHub repository will be trusted to publish Gaston code: ' + repository)
    display('Updates are never applied automatically and require verified signed release tags.')
    if confirm(f'Type {repository} to trust this publisher: ').strip() != repository:
        raise UpdateError('Publisher confirmation declined; no changes made')
    _put_json(store(root) / 'channel.json', {'repository': repository, 'configured_at': time.time()})
    (store(root) / 'check.json').unlink(missing_ok=True)
    display('Trusted update source configured. Gaston commands are unchanged.')


def _github_url(repository: str, suffix: str) -> str:
    if not REPOSITORY.fullmatch(repository):
        raise UpdateError('Invalid trusted repository')
    return 'https://api.github.com/repos/' + repository + '/' + suffix


def _github_download_url(url: str, *, initial=False) -> None:
    """Permit only exact GitHub HTTPS hosts, including before a redirect."""
    allowed = ('api.github.com',) if initial else ('api.github.com', 'codeload.github.com')
    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or parsed.netloc.lower() not in allowed
            or any(ord(c) <= 32 or ord(c) == 127 for c in url)
            or '\\' in url):
        raise UpdateError('Only trusted GitHub HTTPS endpoints are allowed')


def _github_token():
    """Use the user's existing GitHub CLI login, never project configuration."""
    # Resolve PATH outside the current project, including on Windows. Do not
    # execute a workspace-relative shim or pass credentials on a command line.
    home = Path.home().resolve()
    cwd = Path.cwd().resolve()
    entries = [p for p in os.environ.get('PATH', '').split(os.pathsep)
               if p and Path(p).is_absolute() and
               (cwd == home or not Path(p).resolve().is_relative_to(cwd))]
    gh = shutil.which('gh', path=os.pathsep.join(entries)) if entries else None
    if not gh or not Path(gh).is_absolute():
        return None
    if cwd != home and Path(gh).resolve().is_relative_to(cwd):
        return None
    env = dict(os.environ)
    env['GH_PROMPT_DISABLED'] = '1'
    try:
        result = subprocess.run([gh, 'auth', 'token', '--hostname', 'github.com'],
                                cwd=home, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=5, check=False,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    try:
        token = result.stdout.decode('ascii').strip()
    except UnicodeError:
        return None
    return token if re.fullmatch(r'[A-Za-z0-9_-]{1,512}', token) else None


class _GitHubRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _github_download_url(newurl)
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            # Never propagate API authorization across a redirect, even to
            # codeload. GitHub provides its own short-lived archive URL.
            redirected.remove_header('Authorization')
        return redirected


def _windows_system_curl() -> Path:
    """Use the OS-supplied executable, never curl from a project or PATH."""
    import ctypes
    from ctypes import wintypes
    get_directory = ctypes.WinDLL('kernel32', use_last_error=True).GetSystemDirectoryW
    get_directory.argtypes = [wintypes.LPWSTR, wintypes.UINT]
    get_directory.restype = wintypes.UINT
    buf = ctypes.create_unicode_buffer(32768)
    length = get_directory(buf, len(buf))
    if not length or length >= len(buf):
        raise UpdateError('Cannot locate the Windows system directory')
    curl = Path(buf.value) / 'curl.exe'
    if not curl.is_file():
        raise UpdateError('Windows system curl.exe is unavailable')
    return curl


def _parse_windows_http_response(stdout: bytes) -> tuple[int, str]:
    # System curl can translate write-out LF to CRLF when stdout is a pipe.
    # Normalize only the separator, never the destination URL.
    status, separator, redirect = stdout.partition(b'\n')
    status = status.removesuffix(b'\r')
    if not separator or not re.fullmatch(rb'[0-9]{3}', status):
        raise UpdateError('Invalid Windows GitHub HTTP response')
    try:
        return int(status), redirect.decode('utf-8', errors='strict')
    except UnicodeDecodeError as exc:
        raise UpdateError('Invalid Windows GitHub redirect encoding') from exc


def _download_windows_native(url: str, limit: int, *, token=None) -> bytes:
    """Retry certificate-chain failures with Windows' native HTTPS transport.

    No user curl config, certificate override, insecure flag, PATH lookup or
    automatic redirects. Every redirect is checked before requesting it.
    The caller still performs all signed tag and archive verification.
    """
    _github_download_url(url, initial=True)
    curl = _windows_system_curl()
    env = dict(os.environ)
    for name in ('CURL_CA_BUNDLE', 'SSL_CERT_FILE', 'SSL_CERT_DIR', 'SSLKEYLOGFILE'):
        env.pop(name, None)
    deadline = time.monotonic() + 30
    with tempfile.TemporaryDirectory(prefix='gaston-https-') as directory:
        body = Path(directory) / 'body'
        for _ in range(4):
            _github_download_url(url)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise UpdateError('Windows GitHub download timed out')
            command = [
                str(curl), '--disable', '--silent', '--show-error', '--globoff',
                '--proto', '=https', '--connect-timeout', '10',
                '--max-time', str(max(1, int(remaining))),
                '--max-filesize', str(limit), '--output', str(body),
                '--write-out', '%{http_code}\n%{redirect_url}',
                '--header', 'Accept: application/vnd.github+json',
                '--header', 'X-GitHub-Api-Version: 2022-11-28',
                '--user-agent', AGENT, '--url', url,
            ]
            # curl reads the header from stdin, not argv or disk.
            options = {'stdin': subprocess.DEVNULL}
            if token and urlsplit(url).netloc.lower() == 'api.github.com':
                command.extend(['--header', '@-'])
                options = {'input': ('Authorization: Bearer ' + token + '\n').encode('ascii')}
            try:
                result = subprocess.run(
                    command, cwd=directory, env=env, **options,
                    capture_output=True, timeout=remaining + 1, check=False,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise UpdateError('Windows native GitHub download failed: ' + str(exc)) from exc
            if result.returncode == 63 or (body.exists() and body.stat().st_size > limit):
                raise UpdateError('GitHub response exceeded size limit')
            if result.returncode != 0:
                # Avoid printing proxy credentials or arbitrary remote output.
                raise UpdateError('Windows native GitHub HTTPS failed (curl exit '
                                  + str(result.returncode) + ')')
            status, redirect = _parse_windows_http_response(result.stdout)
            if status in (301, 302, 303, 307, 308):
                _github_download_url(redirect)
                url = redirect
                token = None
                continue
            if status != 200 or not body.is_file():
                raise _GitHubHTTPError(status)
            with body.open('rb') as stream:
                payload = stream.read(limit + 1)
            if len(payload) > limit:
                raise UpdateError('GitHub response exceeded size limit')
            return payload
    raise UpdateError('Too many GitHub redirects')


class _GitHubHTTPError(UpdateError):
    """Sanitized HTTP failure, shared by both HTTPS transports."""
    def __init__(self, status: int, *, rate_limited=False):
        self.status = status
        self.rate_limited = rate_limited or status == 429
        super().__init__(f'GitHub release endpoint returned HTTP {status}')


def _download(url: str, limit: int) -> bytes:
    _github_download_url(url, initial=True)
    # Use the official publisher's existing GitHub CLI login before consuming
    # anonymous IP quota. Never use credentials for another publisher.
    official = urlsplit(url).path.lower().startswith('/repos/' + OFFICIAL_REPOSITORY.lower() + '/')
    token = _github_token() if official else None
    for attempt in range(2):
        req = Request(url, headers={'Accept': 'application/vnd.github+json', 'User-Agent': AGENT,
                                    'X-GitHub-Api-Version': '2022-11-28'})
        if token:
            req.add_unredirected_header('Authorization', 'Bearer ' + token)
        try:
            try:
                with build_opener(_GitHubRedirect()).open(req, timeout=10) as reply:
                    _github_download_url(reply.geturl())
                    if reply.headers.get('Content-Length') and int(reply.headers['Content-Length']) > limit:
                        raise UpdateError('GitHub response exceeded size limit')
                    payload = reply.read(limit + 1)
                    if len(payload) > limit:
                        raise UpdateError('GitHub response exceeded size limit')
                    return payload
            except HTTPError as exc:
                status = exc.code
                headers = exc.headers or {}
                limited = (status == 403 and (
                    headers.get('X-RateLimit-Remaining') == '0'
                    or bool(headers.get('Retry-After'))
                    or 'rate limit' in str(exc.reason).lower()))
                exc.close()
                raise _GitHubHTTPError(status, rate_limited=limited) from None
            except (URLError, TimeoutError, ssl.SSLCertVerificationError) as exc:
                reason = exc.reason if isinstance(exc, URLError) else exc
                if os.name == 'nt' and isinstance(reason, ssl.SSLCertVerificationError):
                    return (_download_windows_native(url, limit, token=token) if token
                            else _download_windows_native(url, limit))
                # Exceptions can contain a private signed archive URL.
                raise UpdateError('Could not reach trusted GitHub release endpoint (' +
                                  type(reason).__name__ + ')') from None
        except _GitHubHTTPError as exc:
            if attempt == 0 and token and not exc.rate_limited and exc.status in (401, 403, 404):
                # A stale login must not break a public release. Retry once
                # anonymously, never send credentials to another host.
                token = None
                continue
            if exc.rate_limited:
                raise UpdateError(f'GitHub API rate limit exceeded (HTTP {exc.status}); '
                                  'no release was installed. ' +
                                  ('Wait for the authenticated quota to reset.'
                                   if token else 'Authenticate GitHub CLI or wait for the anonymous quota to reset.')) from None
            if exc.status in (401, 403, 404):
                raise UpdateError(f'GitHub HTTP {exc.status}: verify repository access or API rate limit. '
                                  'For private Gaston releases, accept the invitation and authenticate GitHub CLI.') from None
            raise
    raise UpdateError('GitHub authentication unsuccessful')


def _fetch_json(url: str) -> dict:
    try:
        value = json.loads(_download(url, MAX_JSON))
    except (UnicodeDecodeError, ValueError) as exc:
        raise UpdateError('GitHub returned invalid JSON') from exc
    if not isinstance(value, dict):
        raise UpdateError('GitHub returned invalid release metadata')
    return value


def latest(repository: str, *, fetch=_fetch_json) -> dict:
    data = fetch(_github_url(repository, 'releases/latest'))
    tag = data.get('tag_name')
    version(tag)
    if data.get('draft') or data.get('prerelease') or data.get('published_at') is None:
        raise UpdateError('No published stable GitHub release')
    return {'tag': tag, 'notes': str(data.get('body') or '')[:4000],
            'url': str(data.get('html_url') or ''), 'published_at': data['published_at']}


# Ed25519 verification (RFC 8032, section 5.1). Gaston has no cryptography
# dependency and gpg is not present on every supported host. Only public data is
# handled here, so constant-time arithmetic is unnecessary. Points use extended
# coordinates (X, Y, Z, T) with x=X/Z, y=Y/Z and x*y=T/Z.
_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, -1, _P) % _P


def _ed25519_add(a, b):
    x = (a[1] - a[0]) * (b[1] - b[0]) % _P
    y = (a[1] + a[0]) * (b[1] + b[0]) % _P
    t = 2 * a[3] * b[3] * _D % _P
    z = 2 * a[2] * b[2] % _P
    e, f, g, h = y - x, z - t, z + t, y + x
    return e * f % _P, g * h % _P, f * g % _P, e * h % _P


def _ed25519_multiply(scalar: int, point):
    result = (0, 1, 1, 0)
    while scalar:
        if scalar & 1:
            result = _ed25519_add(result, point)
        point = _ed25519_add(point, point)
        scalar >>= 1
    return result


def _ed25519_point(encoded: bytes):
    """Decode a compressed point, or return None when it is not on the curve."""
    y = int.from_bytes(encoded, 'little')
    sign, y = y >> 255, y & ((1 << 255) - 1)
    if y >= _P:
        return None
    square = (y * y - 1) * pow(_D * y * y + 1, -1, _P) % _P
    x = pow(square, (_P + 3) // 8, _P)
    if (x * x - square) % _P:
        x = x * pow(2, (_P - 1) // 4, _P) % _P
    if (x * x - square) % _P or (x == 0 and sign):
        return None
    if x & 1 != sign:
        x = _P - x
    return x, y, 1, x * y % _P


_BASE = _ed25519_point((4 * pow(5, -1, _P) % _P).to_bytes(32, 'little'))


def _ed25519_valid(public_key: bytes, signature: bytes, message: bytes) -> bool:
    if len(public_key) != 32 or len(signature) != 64:
        return False
    key, commitment = _ed25519_point(public_key), _ed25519_point(signature[:32])
    scalar = int.from_bytes(signature[32:], 'little')
    if key is None or commitment is None or scalar >= _L:
        return False
    challenge = int.from_bytes(
        hashlib.sha512(signature[:32] + public_key + message).digest(), 'little') % _L
    left = _ed25519_multiply(scalar, _BASE)
    right = _ed25519_add(commitment, _ed25519_multiply(challenge, key))
    return ((left[0] * right[2] - right[0] * left[2]) % _P == 0
            and (left[1] * right[2] - right[1] * left[2]) % _P == 0)


def _signature_packet(armored: str) -> bytes:
    """Return the body of the only OpenPGP packet in an armored Git signature."""
    lines = armored.strip().splitlines()
    if (len(lines) < 4 or lines[0] != '-----BEGIN PGP SIGNATURE-----'
            or lines[-1] != '-----END PGP SIGNATURE-----' or '' not in lines):
        raise UpdateError('Release tag has no OpenPGP signature')
    # The optional "=" line is a transport checksum, not a security property.
    encoded = [line for line in lines[lines.index('') + 1:-1] if not line.startswith('=')]
    try:
        raw = base64.b64decode(''.join(encoded), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise UpdateError('Release tag signature is malformed') from exc
    # Tag 2 (signature) with a one-octet length, in the old or new packet format.
    # An Ed25519 signature always fits; anything after it is refused.
    if (len(raw) < 2 or raw[0] not in (0x88, 0xC2) or (raw[0] == 0xC2 and raw[1] >= 192)
            or len(raw) != 2 + raw[1]):
        raise UpdateError('Release tag signature is not a single supported OpenPGP signature')
    return raw[2:]


def _parse_signature(body: bytes) -> tuple[str, bytes, str, bytes]:
    """Return signer fingerprint, signed trailer, hash name and Ed25519 signature.

    Accepts exactly what GnuPG writes for a Git tag: a version 4 signature over
    binary data (type 0x00), made by an EdDSA key (algorithm 22, RFC 9580).
    """
    hashes = {8: 'sha256', 9: 'sha384', 10: 'sha512'}
    if body[:3] != b'\x04\x00\x16' or len(body) < 6 or body[3] not in hashes:
        raise UpdateError('Release tag signature uses an unsupported algorithm')
    end = 6 + int.from_bytes(body[4:6], 'big')
    if end > len(body):
        raise UpdateError('Release tag signature is malformed')
    hashed, signer, offset = body[:end], [], 6
    # The issuer must come from the hashed area: the rest is not signed.
    while offset < end:
        length = body[offset]
        if not 0 < length < 192 or offset + 1 + length > end:
            raise UpdateError('Release tag signature is malformed')
        kind, value = body[offset + 1] & 0x7F, body[offset + 2:offset + 1 + length]
        if kind == 33 and len(value) == 21 and value[0] == 4:
            signer.append(value[1:].hex())
        offset += 1 + length
    if offset != end or len(signer) != 1:
        raise UpdateError('Release tag signature does not identify its signing key')
    # Skip the unhashed area and the two-octet digest hint, then read R and S as
    # multiprecision integers, which drop leading zero octets.
    offset = end + 2 + int.from_bytes(body[end:end + 2], 'big') + 2
    parts = []
    for _ in range(2):
        size = (int.from_bytes(body[offset:offset + 2], 'big') + 7) // 8
        value = body[offset + 2:offset + 2 + size]
        if len(value) != size or not 0 < size <= 32:
            raise UpdateError('Release tag signature is malformed')
        parts.append(value.rjust(32, b'\0'))
        offset += 2 + size
    if offset != len(body):
        raise UpdateError('Release tag signature is malformed')
    trailer = hashed + b'\x04\xff' + len(hashed).to_bytes(4, 'big')
    return signer[0], trailer, hashes[body[3]], b''.join(parts)


def release_key_commit(payload: str, signature: str, tag: str, *, keys=None) -> str:
    """Return the commit a trusted release key signed for this tag, or refuse.

    The tag name and commit are read from the signed text itself, not from
    unsigned fields around it.
    """
    keys = TRUSTED_RELEASE_KEYS if keys is None else keys
    if not isinstance(payload, str) or not isinstance(signature, str):
        raise UpdateError('Release tag has no OpenPGP signature')
    signer, trailer, algorithm, value = _parse_signature(_signature_packet(signature))
    if signer not in keys:
        raise UpdateError(
            f'Release {tag} is signed by {signer.upper()}, which is not a Gaston release key '
            'known to this version. Nothing was installed. If the maintainer announced a new '
            'release key, follow "Release keys" in docs/UPDATES.md of the official repository.')
    digest = hashlib.new(algorithm, payload.encode('utf-8') + trailer).digest()
    if not _ed25519_valid(bytes.fromhex(keys[signer]['public_key']), value, digest):
        raise UpdateError(f'Release {tag} has an invalid release key signature; nothing was installed')
    signed = re.match(r'object ([0-9a-f]{40})\ntype commit\ntag ([^\n]+)\ntagger ', payload)
    if not signed or signed.group(2) != tag:
        raise UpdateError('Signed tag does not name this release and its commit')
    return signed.group(1)


def signed_release_commit(repository: str, tag: str, *, fetch=_fetch_json) -> str:
    """Fail closed unless GitHub verifies a cryptographically signed tag object.

    Official releases must also carry a trusted release key signature. A
    publisher configured with --set-repo has its own keys, so it is identified
    by its repository and GitHub's verification only.
    """
    version(tag)
    ref = fetch(_github_url(repository, 'git/ref/tags/' + quote(tag)))
    obj = ref.get('object')
    if not isinstance(obj, dict) or obj.get('type') != 'tag' or not SHA.fullmatch(str(obj.get('sha', ''))):
        raise UpdateError('Release must use an annotated, signed Git tag')
    signed = fetch(_github_url(repository, 'git/tags/' + obj['sha']))
    verification = signed.get('verification') or {}
    commit = signed.get('object') or {}
    if signed.get('tag') != tag or verification.get('verified') is not True or verification.get('reason') != 'valid':
        raise UpdateError('GitHub has not verified the release tag signature')
    if commit.get('type') != 'commit' or not SHA.fullmatch(str(commit.get('sha', ''))):
        raise UpdateError('Verified tag must target a commit')
    if repository.casefold() == OFFICIAL_REPOSITORY.casefold():
        trusted = release_key_commit(verification.get('payload'), verification.get('signature'), tag)
        if trusted != commit['sha'].lower():
            raise UpdateError('GitHub and the signed release tag disagree about the release commit')
    return commit['sha']


def _check(root: Path, *, fetch=_fetch_json, now=None, force=False) -> dict | None:
    repo = configured_repository(root)
    if not repo:
        return None
    now = time.time() if now is None else now
    path = store(root) / 'check.json'
    if path.is_file() and not force:
        saved = _read_json(path)
        elapsed = now - saved.get('checked_at', 0) if isinstance(saved.get('checked_at'), (int, float)) else -1
        if saved.get('repository') == repo and 0 <= elapsed < (ERROR_RETRY_SECONDS if saved.get('error') else CACHE_SECONDS):
            return saved
    try:
        found = latest(repo, fetch=fetch)
        data = {'repository': repo, 'checked_at': now, **found}
    except UpdateError as exc:
        data = {'repository': repo, 'checked_at': now, 'error': str(exc)}
    _put_json(path, data)
    return data


def _show_notice(root: Path, cache: dict, display=print):
    if not cache or 'tag' not in cache:
        return
    import evolution
    current = evolution.manifest(root).get('build', '')
    try:
        if version(cache['tag']) > version('v' + current):
            display(f'Gaston update available: {cache["tag"]} (installed v{current}). Run dev update to review.')
    except UpdateError:
        return


def notice(root: Path):
    """Non-blocking launch notice: show cached result; refresh in detached worker.

    Network failures never stop engineering sessions. Check no more than daily.
    """
    try:
        repo = configured_repository(root)
        if not repo:
            return
        path = store(root) / 'check.json'
        cache = _read_json(path) if path.is_file() else {}
        if cache.get('repository') == repo:
            _show_notice(root, cache, display=lambda msg: print(msg, file=sys.stderr))
        ttl = ERROR_RETRY_SECONDS if cache.get('error') else CACHE_SECONDS
        elapsed = time.time() - cache['checked_at'] if isinstance(cache.get('checked_at'), (int, float)) else -1
        if cache.get('repository') == repo and 0 <= elapsed < ttl:
            return
        command = [sys.executable, str(Path(__file__).resolve()), '--refresh', str(Path(root).resolve())]
        flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        subprocess.Popen(command, cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, close_fds=True,
                         creationflags=flags, **({'start_new_session': True} if os.name != 'nt' else {}))
    except (OSError, ValueError, UpdateError):
        return


def _refresh(root: Path):
    from platform_compat import file_lock
    with file_lock(store(root) / 'refresh.lock', nonblocking=True):
        _check(root)


def _validated_manifest(root: Path, manifest: dict, expected_tag: str | None = None) -> dict[str, str]:
    import uninstall
    if not isinstance(manifest, dict):
        raise UpdateError('Invalid release manifest')
    build = manifest.get('build')
    release = manifest.get('release')
    if expected_tag is not None and (release != expected_tag or build != expected_tag.removeprefix('v')):
        raise UpdateError('Release tag and manifest version disagree')
    version(release)
    if build != release.removeprefix('v'):
        raise UpdateError('Manifest version is inconsistent')
    files = manifest.get('files')
    if not isinstance(files, dict) or not files:
        raise UpdateError('Missing manifest files')
    for rel, digest in files.items():
        if not isinstance(rel, str):
            raise UpdateError('Non-string manifest file name')
        path = PurePosixPath(rel)
        if (path.is_absolute() or '..' in path.parts or '\\' in rel
                or rel == MANIFEST or not uninstall._known_manifest_path(rel)
                or rel == '.agentic/config.json' or any(p in ('local', 'runs', 'tasks', 'custom') for p in path.parts)
                or not re.fullmatch('[0-9a-f]{64}', str(digest))):
            raise UpdateError('Unsafe or unexpected manifest entry: ' + str(rel))
    return files


def _archive_files(archive: bytes, expected: dict[str, str]) -> dict[str, tuple[bytes, int]]:
    output = {}
    total = 0
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        entries = z.infolist()
        files = [info for info in entries if not info.is_dir()]
        if len(files) > 2000:
            raise UpdateError('Unreasonable archive entry count')
        roots = {PurePosixPath(info.filename).parts[0] for info in files}
        if len(roots) != 1:
            raise UpdateError('Unexpected GitHub archive structure')
        seen = set()
        needed = set(expected) | {MANIFEST}
        for info in files:
            parts = PurePosixPath(info.filename).parts
            if len(parts) < 2 or any(p in ('', '.', '..') for p in parts) or info.filename.startswith('/') or '\\' in info.filename:
                raise UpdateError('Unsafe path inside GitHub archive')
            rel = '/'.join(parts[1:])
            if rel.casefold() in seen:
                raise UpdateError('Case-colliding or repeated archive files')
            seen.add(rel.casefold())
            if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                raise UpdateError('Archive symlinks are forbidden')
            if rel not in needed:
                continue
            total += info.file_size
            if info.file_size > 4 * 1024 * 1024 or total > MAX_UNPACKED:
                raise UpdateError('Unreasonable toolkit payload size')
            with z.open(info) as fh:
                data = fh.read(info.file_size + 1)
            if len(data) != info.file_size:
                raise UpdateError('Corrupt archive entry')
            if rel in expected and hashlib.sha256(data).hexdigest() != expected[rel]:
                raise UpdateError('Release file hash does not match its manifest: ' + rel)
            mode = (info.external_attr >> 16) & 0o777
            output[rel] = (data, mode)
    if needed != set(output):
        raise UpdateError('Archive is missing toolkit files: ' + ', '.join(sorted(needed-set(output))[:3]))
    return output


def _validate_candidate(archive: bytes, tag: str):
    # First read only the manifest to know the exact files that may be installed.
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        manifests = [n for n in z.namelist() if n.endswith('/' + MANIFEST)]
        if len(manifests) != 1:
            raise UpdateError('Expected exactly one manifest in archive')
        if z.getinfo(manifests[0]).file_size > MAX_JSON:
            raise UpdateError('Manifest too large')
        try:
            manifest = json.loads(z.read(manifests[0]))
        except (ValueError, UnicodeError) as exc:
            raise UpdateError('Invalid manifest in release') from exc
    files = _validated_manifest(Path('.'), manifest, tag)
    payload = _archive_files(archive, files)
    # Protect against duplicate zip entries and misplaced manifest.
    if json.loads(payload[MANIFEST][0]) != manifest:
        raise UpdateError('Manifest payload mismatch')
    return manifest, payload


@contextmanager
def _exclusive_launch_lock(root: Path):
    from platform_compat import file_lock
    try:
        with file_lock(root / '.agentic/local/evolution-launch.lock', nonblocking=True):
            yield
    except BlockingIOError as exc:
        raise UpdateError('A Gaston session is active. Finish it before updating.') from exc


def _verify_workspace(root: Path, manifest: dict) -> dict:
    from evolution import digest, safe
    files = _validated_manifest(root, manifest)
    for rel, sha in files.items():
        path = safe(root, rel)
        if not path.is_file() or digest(path) != sha:
            raise UpdateError('Modified or missing Gaston toolkit file; update refused: ' + rel)
    return files


def _backup(root: Path, original: dict, next_files: dict, saved_manifest: bytes) -> tuple[str, Path]:
    from evolution import safe
    identifier = 'u-' + secrets.token_hex(12)
    folder = store(root) / 'backups' / identifier
    folder.mkdir(parents=True, exist_ok=False, mode=0o700)
    for rel in original:
        src = safe(root, rel)
        dst = folder / 'toolkit' / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    dst = folder / 'toolkit' / MANIFEST
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(saved_manifest)
    _put_json(folder / 'record.json', {'old': original, 'next': next_files, 'created_at': time.time()})
    return identifier, folder


def _restore(root: Path, identifier: str) -> None:
    from evolution import atomic, digest, safe
    if not re.fullmatch(r'u-[0-9a-f]{24}', identifier):
        raise UpdateError('Invalid recovery snapshot ID')
    folder = store(root) / 'backups' / identifier
    record = _read_json(folder / 'record.json')
    old = record['old']
    new = record['next']
    _validated_manifest(root, {**_read_json(folder / 'toolkit' / MANIFEST), 'files': old})
    _validated_manifest(root, {**_read_json(folder / 'toolkit' / MANIFEST), 'files': new})
    for rel, sha in old.items():
        src = folder / 'toolkit' / rel
        if src.is_symlink() or not src.is_file() or digest(src) != sha:
            raise UpdateError('Recovery snapshot is corrupt: ' + rel)
    # A crash or intervening local edit must never make recovery delete an
    # unrelated pre-existing file. Preflight EVERY new-only target before
    # modifying even the first old toolkit file.
    for rel in set(new) - set(old):
        target = safe(root, rel)
        if target.exists() and (not target.is_file() or digest(target) != new[rel]):
            raise UpdateError('Unrecognized new-file content; manual recovery required: ' + rel)
    # Restore original files first, then remove only verified new-only entries.
    for rel in old:
        src = folder / 'toolkit' / rel
        atomic(safe(root, rel), src.read_bytes(), src.stat().st_mode)
    for rel in set(new)-set(old):
        dest = safe(root, rel)
        if dest.is_file():
            dest.unlink()  # already verified to match the installed release
    atomic(safe(root, MANIFEST), (folder / 'toolkit' / MANIFEST).read_bytes(), 0o644)
    _verify_workspace(root, _read_json(root / MANIFEST))


def recover(root: Path) -> bool:
    """Restore after a killed update before permitting any CLI command.

    Normalize the trusted workspace root before accessing update metadata.
    macOS aliases /var to /private/var; checking unnormalized ancestors would
    otherwise reject valid metadata despite using a canonical backup path.
    Symlinks *inside* the workspace remain rejected by evolution.safe.
    """
    root = Path(root).resolve()
    journal = store(root) / 'journal.json'
    if not journal.exists():
        return False
    with _exclusive_launch_lock(root):
        data = _read_json(journal)
        _restore(root, data['backup'])
        journal.unlink()
        print('Gaston: interrupted update rolled back; previous version restored.', file=sys.stderr)
        return True


def install(root: Path, manifest: dict, payload: dict, *, allow_recovery=True):
    """Write only manifest-owned files under an exclusive launcher lock."""
    import evolution
    root = Path(root).resolve()
    current = evolution.read(root / MANIFEST)
    old_files = _verify_workspace(root, current)
    next_files = _validated_manifest(root, manifest, manifest['release'])
    if version(manifest['release']) <= version(current['release']):
        raise UpdateError('Release is not newer than installed Gaston')
    if set(next_files) | {MANIFEST} != set(payload):
        raise UpdateError('Incomplete candidate')
    for rel in next_files:
        if hashlib.sha256(payload[rel][0]).hexdigest() != next_files[rel]:
            raise UpdateError('Candidate hash mismatch: ' + rel)
    with _exclusive_launch_lock(root):
        if not evolution.idle(root):
            raise UpdateError('Managed agents or tasks are active. Finish them before updating.')
        local_evolution = root / '.agentic/local/evolution'
        if any((local_evolution / key).exists() for key in ('pending.json', 'journal.json')):
            raise UpdateError('Pending local evolution must be resolved before updating')
        if (store(root) / 'journal.json').exists():
            raise UpdateError('Unrecovered previous update; restart dev to recover')
        # Recheck after lock acquisition to prevent simultaneous local edits.
        current = evolution.read(root / MANIFEST)
        old_files = _verify_workspace(root, current)
        # Do not take a backup or create a rollback journal until additions
        # are known not to collide with an app-owned or user-owned file.
        for rel in set(next_files) - set(old_files):
            if evolution.safe(root, rel).exists():
                raise UpdateError('Refusing to overwrite non-toolkit file: ' + rel)
        manifest_bytes = (root / MANIFEST).read_bytes()
        identifier, _ = _backup(root, old_files, next_files, manifest_bytes)
        journal = store(root) / 'journal.json'
        _put_json(journal, {'backup': identifier, 'target': manifest['release']})
        try:
            for rel in sorted(next_files):
                target = evolution.safe(root, rel)
                if rel not in old_files and target.exists():
                    raise UpdateError('Refusing to overwrite non-toolkit file: ' + rel)
                original_mode = target.stat().st_mode if target.exists() else payload[rel][1]
                mode = 0o755 if rel == 'dev' else (original_mode & 0o777 if rel in old_files else (payload[rel][1] or 0o644))
                evolution.atomic(target, payload[rel][0], mode)
            for rel in sorted(set(old_files)-set(next_files)):
                target = evolution.safe(root, rel)
                if not target.is_file() or evolution.digest(target) != old_files[rel]:
                    raise UpdateError('Obsolete toolkit file changed during update: ' + rel)
                target.unlink()
            evolution.atomic(root / MANIFEST, payload[MANIFEST][0], 0o644)
            _verify_workspace(root, manifest)
            from release_audit import audit
            audit_result = audit(root)
            if audit_result['status'] != 'pass':
                raise UpdateError('Release integrity audit failed: ' + repr(audit_result['failures'][:3]))
        except BaseException:
            if allow_recovery:
                _restore(root, identifier)
                journal.unlink(missing_ok=True)
            raise
        journal.unlink()
        # Keep the backup for explicit manual recovery; do not delete saved state.
        return identifier


def command(root: Path, argv: list[str], *, confirm=input, display=print,
            fetch=_fetch_json, download=_download):
    parser = argparse.ArgumentParser(prog='dev update', description='Review and install signed Gaston GitHub releases')
    parser.add_argument('--check', action='store_true', help='Check for an update without installing')
    parser.add_argument('--set-repo', metavar='OWNER/REPO', help='Trust the public official Gaston repository')
    arguments = parser.parse_args(argv)
    if arguments.set_repo:
        set_repository(root, arguments.set_repo, confirm=confirm, display=display)
        return 0
    repo = configured_repository(root)
    if not repo:
        display('No official public Gaston repository is configured yet.')
        display('Once it exists, run dev update --set-repo OWNER/REPO once. No update was downloaded.')
        return 2
    found = latest(repo, fetch=fetch)
    current = _read_json(Path(root) / MANIFEST)
    _validated_manifest(root, current)
    if version(found['tag']) <= version(current['release']):
        display(f'Gaston is current: {current["release"]} (trusted source: {repo}).')
        return 0
    display(f'Gaston: {current["release"]} to {found["tag"]} (publisher: {repo})')
    if found['notes']:
        display('Release notes:\n' + found['notes'])
    if arguments.check:
        return 0
    display('Checking the signed tag and candidate integrity before approval...')
    commit = signed_release_commit(repo, found['tag'], fetch=fetch)
    # Archive is pinned to the VERIFIED tag's commit, never a floating branch.
    raw = download(_github_url(repo, 'zipball/' + commit), MAX_ARCHIVE)
    manifest, payload = _validate_candidate(raw, found['tag'])
    if confirm(f'Type INSTALL {found["tag"]} to update only Gaston toolkit files: ').strip() != 'INSTALL ' + found['tag']:
        display('Update cancelled. No files changed.')
        return 0
    backup = install(root, manifest, payload)
    _put_json(store(root) / 'check.json', {'repository':repo,'checked_at':time.time(),**found})
    display(f'Gaston updated to {found["tag"]}. Recovery snapshot: .agentic/local/update/backups/{backup}')
    return 0


def main(root: Path, argv: list[str]) -> int:
    try:
        return command(root, argv)
    except (UpdateError, OSError, ValueError, zipfile.BadZipFile, KeyError) as exc:
        print('Gaston update: ' + str(exc), file=sys.stderr)
        return 2


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--refresh':
        try:
            _refresh(Path(sys.argv[2]))
        except (OSError, UpdateError, BlockingIOError):
            pass
    else:
        raise SystemExit('Internal updater; use dev update')
