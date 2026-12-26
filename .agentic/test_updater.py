"""Offline security, compatibility, and transaction tests for official GitHub updates."""
from __future__ import annotations

import base64
from contextlib import redirect_stdout
from io import BytesIO, StringIO
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import updater
import evolution


SHIPPED_KEYS = updater.TRUSTED_RELEASE_KEYS

# A tag signed by GnuPG 2 with a throwaway key, so the parser is checked against
# a real producer and not only against ReleaseKey below.
GNUPG_TAG = {
    'fingerprint': 'f8556731449e0e8bb07585413e37d9e1fb58766e',
    'public_key': 'f260f6a89738d92aea53fc7f0e351e5d057f012ad20a037bb7981d99fdddb315',
    'payload': (
        'object cccccccccccccccccccccccccccccccccccccccc\n'
        'type commit\n'
        'tag v9.9.9\n'
        'tagger Test <test@example.invalid> 1 +0000\n'
        '\n'
        'Test\n'),
    'signature': (
        '-----BEGIN PGP SIGNATURE-----\n'
        '\n'
        'iHUEABYKAB0WIQT4VWcxRJ4Oi7B1hUE+N9nh+1h2bgUCay8VwQAKCRA+N9nh+1h2\n'
        'bgdrAP9Cwt1eWvrJNfguCwbqPcTTOKU//2EhgfsRVbBGXuKc2QEAop3nLLZd9Pae\n'
        '6nXKC+o2NZqC6opTdGbAsnd/0r4R/QA=\n'
        '=IKem\n'
        '-----END PGP SIGNATURE-----\n'),
}

# The published v2.6.0 tag. The key shipped in updater.py must have signed it.
PUBLISHED_TAG = {
    'tag': 'v2.6.0',
    'commit': '51a752625f0ee511f19c551a627f68e409b4aa42',
    'payload': (
        'object 51a752625f0ee511f19c551a627f68e409b4aa42\n'
        'type commit\n'
        'tag v2.6.0\n'
        'tagger Gaston Release <gaoussoudiarra658@gmail.com> 1797973285 +0000\n'
        '\n'
        'Gaston v2.6.0\n'),
    'signature': (
        '-----BEGIN PGP SIGNATURE-----\n'
        '\n'
        'iHUEABYKAB0WIQRkUhrv4sJpjOU+acOOdEk+j1N/+AUCayrlJQAKCRCOdEk+j1N/\n'
        '+HP+APsGSA2KtlF6CVAOm6t9UA9spqP5gC3X8uwEMdNr/KmvHgD/WewtiaAquae2\n'
        '4EFdMkx0PdBAdwvQWmONn+Jy5GOmsA0=\n'
        '=3l7s\n'
        '-----END PGP SIGNATURE-----\n'),
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


class ReleaseKey:
    """Test-only Ed25519 signer producing the packets GnuPG writes for a Git tag."""

    def __init__(self, name: str):
        expanded = hashlib.sha512(name.encode()).digest()
        self.scalar = (int.from_bytes(expanded[:32], 'little') & ((1 << 254) - 8)) | (1 << 254)
        self.prefix = expanded[32:]
        self.public = self.encode(updater._ed25519_multiply(self.scalar, updater._BASE))
        self.fingerprint = hashlib.sha1(name.encode()).hexdigest()

    @staticmethod
    def encode(point) -> bytes:
        inverse = pow(point[2], -1, updater._P)
        x, y = point[0] * inverse % updater._P, point[1] * inverse % updater._P
        return (y | (x & 1) << 255).to_bytes(32, 'little')

    def trusted(self) -> dict:
        return {self.fingerprint: {'created': 0, 'public_key': self.public.hex()}}

    def sign(self, payload: str, *, claimed: str | None = None) -> str:
        issuer = bytes.fromhex(claimed or self.fingerprint)
        subpackets = b'\x16\x21\x04' + issuer + b'\x05\x02\x00\x00\x00\x01'
        hashed = b'\x04\x00\x16\x0a' + len(subpackets).to_bytes(2, 'big') + subpackets
        message = hashlib.sha512(payload.encode() + hashed + b'\x04\xff'
                                 + len(hashed).to_bytes(4, 'big')).digest()
        nonce = int.from_bytes(hashlib.sha512(self.prefix + message).digest(), 'little') % updater._L
        commitment = self.encode(updater._ed25519_multiply(nonce, updater._BASE))
        challenge = int.from_bytes(hashlib.sha512(commitment + self.public + message).digest(), 'little')
        scalar = ((nonce + challenge * self.scalar) % updater._L).to_bytes(32, 'little')
        body = hashed + b'\x00\x0a\x09\x10' + issuer[-8:] + message[:2]
        for part in (commitment, scalar):
            part = part.lstrip(b'\0')
            bits = len(part) * 8 - (8 - part[0].bit_length())
            body += bits.to_bytes(2, 'big') + part
        packet = base64.b64encode(b'\x88' + bytes([len(body)]) + body).decode()
        lines = [packet[i:i + 64] for i in range(0, len(packet), 64)]
        return '\n'.join(['-----BEGIN PGP SIGNATURE-----', '', *lines, '-----END PGP SIGNATURE-----', ''])


def signed_tag(key: ReleaseKey, tag: str, commit: str, **options) -> dict:
    """The GitHub API's view of a tag it considers verified."""
    payload = f'object {commit}\ntype commit\ntag {tag}\ntagger Test <test@example.invalid> 1 +0000\n\nTest\n'
    return {'tag': tag, 'object': {'type': 'commit', 'sha': commit},
            'verification': {'verified': True, 'reason': 'valid', 'payload': payload,
                             'signature': key.sign(payload, **options)}}


class ReleaseKeyTests(unittest.TestCase):
    TAG, COMMIT = 'v9.9.9', 'b' * 40

    def setUp(self):
        self.key, self.other = ReleaseKey('release'), ReleaseKey('someone else')
        trusted = patch.object(updater, 'TRUSTED_RELEASE_KEYS', self.key.trusted())
        trusted.start()
        self.addCleanup(trusted.stop)

    def commit(self, signed, repository=updater.OFFICIAL_REPOSITORY):
        def fetch(url):
            if '/git/ref/tags/' in url:
                return {'object': {'type': 'tag', 'sha': 'a' * 40}}
            return signed
        return updater.signed_release_commit(repository, self.TAG, fetch=fetch)

    def test_ed25519_rfc8032_vectors(self):
        vectors = [
            ('d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a', '',
             'e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155'
             '5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b'),
            ('3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c', '72',
             '92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da'
             '085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00'),
        ]
        for public, message, signature in vectors:
            public, message, signature = map(bytes.fromhex, (public, message, signature))
            self.assertTrue(updater._ed25519_valid(public, signature, message))
            self.assertFalse(updater._ed25519_valid(public, signature, message + b'!'))
            # The same signature with S + L is a known malleable form.
            larger = int.from_bytes(signature[32:], 'little') + updater._L
            self.assertFalse(updater._ed25519_valid(
                public, signature[:32] + larger.to_bytes(32, 'little'), message))

    def test_gnupg_signature_is_accepted(self):
        keys = {GNUPG_TAG['fingerprint']: {'created': 0, 'public_key': GNUPG_TAG['public_key']}}
        payload, signature = GNUPG_TAG['payload'], GNUPG_TAG['signature']
        self.assertEqual(updater.release_key_commit(payload, signature, 'v9.9.9', keys=keys), 'c' * 40)
        with self.assertRaisesRegex(updater.UpdateError, 'invalid release key signature'):
            updater.release_key_commit(payload.replace('c' * 40, 'd' * 40), signature, 'v9.9.9', keys=keys)

    def test_published_release_matches_the_shipped_key(self):
        with patch.object(updater, 'TRUSTED_RELEASE_KEYS', SHIPPED_KEYS):
            self.assertEqual(updater.release_key_commit(
                PUBLISHED_TAG['payload'], PUBLISHED_TAG['signature'], PUBLISHED_TAG['tag']),
                PUBLISHED_TAG['commit'])

    def test_shipped_fingerprints_belong_to_their_public_keys(self):
        for fingerprint, key in SHIPPED_KEYS.items():
            # OpenPGP v4 fingerprint of an Ed25519 key (RFC 9580, section 5.5.4).
            packet = (b'\x04' + key['created'].to_bytes(4, 'big') + b'\x16\x09'
                      + bytes.fromhex('2b06010401da470f01') + b'\x01\x07\x40'
                      + bytes.fromhex(key['public_key']))
            self.assertEqual(
                hashlib.sha1(b'\x99' + len(packet).to_bytes(2, 'big') + packet).hexdigest(), fingerprint)

    def test_official_release_requires_the_release_key(self):
        self.assertEqual(self.commit(signed_tag(self.key, self.TAG, self.COMMIT)), self.COMMIT)
        verified_elsewhere = signed_tag(self.other, self.TAG, self.COMMIT)
        for repository in ('GAUSST/gaston-agentic', 'gausst/Gaston-Agentic'):
            with self.assertRaisesRegex(updater.UpdateError, 'not a Gaston release key'):
                self.commit(verified_elsewhere, repository)
        # A configured fork signs with its own key and keeps GitHub's check.
        self.assertEqual(self.commit(verified_elsewhere, 'publisher/fork'), self.COMMIT)

    def test_claiming_the_release_key_is_not_enough(self):
        forged = signed_tag(self.other, self.TAG, self.COMMIT, claimed=self.key.fingerprint)
        with self.assertRaisesRegex(updater.UpdateError, 'invalid release key signature'):
            self.commit(forged)

    def test_github_verification_is_still_required(self):
        signed = signed_tag(self.key, self.TAG, self.COMMIT)
        signed['verification'].update(verified=False, reason='expired_key')
        with self.assertRaisesRegex(updater.UpdateError, 'not verified'):
            self.commit(signed)

    def test_signed_text_decides_tag_and_commit(self):
        signed = signed_tag(self.key, self.TAG, self.COMMIT)
        with self.assertRaisesRegex(updater.UpdateError, 'disagree'):
            self.commit({**signed, 'object': {'type': 'commit', 'sha': 'd' * 40}})
        older = signed_tag(self.key, 'v9.9.8', self.COMMIT)
        with self.assertRaisesRegex(updater.UpdateError, 'does not name this release'):
            self.commit({**older, 'tag': self.TAG})

    def test_malformed_signatures_fail_closed(self):
        signed = signed_tag(self.key, self.TAG, self.COMMIT)
        good = signed['verification']['signature']
        packet = base64.b64decode(''.join(good.splitlines()[2:-1]))
        def armor(data):
            return '-----BEGIN PGP SIGNATURE-----\n\n' + base64.b64encode(data).decode() + '\n-----END PGP SIGNATURE-----\n'
        cases = [None, '', 'not armored', armor(b''), armor(packet + packet),
                 good.replace('PGP', 'SSH'), good.replace('\n\n', '\n\n!', 1)]
        cases += [armor(packet[:2] + bytes([packet[2] ^ 1]) + packet[3:])]
        cases += [armor(bytes([0x88, size]) + packet[2:2 + size]) for size in range(len(packet) - 2)]
        for signature in cases:
            signed['verification']['signature'] = signature
            with self.subTest(signature=signature), self.assertRaises(updater.UpdateError):
                self.commit(signed)

    def test_key_change_needs_a_release_signed_by_the_old_key(self):
        import release_audit
        old, new = self.key.trusted(), self.other.trusted()
        def source(keys):
            return 'TRUSTED_RELEASE_KEYS = ' + repr(keys) + '\n'
        def raw(key):
            verification = signed_tag(key, self.TAG, self.COMMIT)['verification']
            return verification['payload'] + verification['signature']
        with patch.object(updater, 'TRUSTED_RELEASE_KEYS', {**old, **new}):
            check = release_audit.validate_release_signer
            # The release introducing the key is signed by the old one.
            self.assertEqual(check(raw(self.key), self.TAG, source(old)), self.COMMIT)
            with self.assertRaisesRegex(updater.UpdateError, 'not a Gaston release key'):
                check(raw(self.other), self.TAG, source(old))
            # Once that release is out, the new key can sign.
            self.assertEqual(check(raw(self.other), self.TAG, source({**old, **new})), self.COMMIT)
            # Releases from before key pinning accept any verified tag.
            self.assertEqual(check(raw(self.key), self.TAG, 'VERSION = 1\n'), self.COMMIT)
        # A removed key can no longer sign.
        with patch.object(updater, 'TRUSTED_RELEASE_KEYS', new):
            with self.assertRaisesRegex(updater.UpdateError, 'not a Gaston release key'):
                check(raw(self.key), self.TAG, source({**old, **new}))
        updater_source = Path(updater.__file__).read_text(encoding='utf-8')
        self.assertEqual(release_audit.release_keys(updater_source), SHIPPED_KEYS)


class AuthenticatedTransportTests(unittest.TestCase):
    URL = 'https://api.github.com/repos/GAUSST/gaston-agentic/releases/latest'

    @staticmethod
    def reply(url):
        from unittest.mock import MagicMock
        reply = MagicMock()
        reply.__enter__.return_value = reply
        reply.geturl.return_value = url
        reply.headers = {}
        reply.read.return_value = b'ok'
        return reply

    def test_official_authenticated_first_avoids_anonymous_rate_limit(self):
        from urllib.error import HTTPError
        def open_request(request, **kwargs):
            if request.get_header('Authorization') != 'Bearer test_token':
                raise HTTPError(self.URL, 403, 'rate limit exceeded',
                                {'X-RateLimit-Remaining': '0'}, BytesIO())
            return self.reply(self.URL)
        with patch.object(updater, 'build_opener') as build, \
             patch.object(updater, '_github_token', return_value='test_token') as token:
            build.return_value.open.side_effect = open_request
            self.assertEqual(updater._download(self.URL, 16), b'ok')
            build.return_value.open.assert_called_once()
            token.assert_called_once()

    def test_stale_login_retries_public_release_anonymously(self):
        from urllib.error import HTTPError
        denied = HTTPError(self.URL, 401, 'bad credentials', {}, BytesIO())
        with patch.object(updater, 'build_opener') as build, \
             patch.object(updater, '_github_token', return_value='stale_token'):
            opener = build.return_value
            opener.open.side_effect = [denied, self.reply(self.URL)]
            self.assertEqual(updater._download(self.URL, 16), b'ok')
            first, second = [call.args[0] for call in opener.open.call_args_list]
            self.assertEqual(first.get_header('Authorization'), 'Bearer stale_token')
            self.assertIsNone(second.get_header('Authorization'))

    def test_no_login_public_compatibility_and_rate_limit(self):
        from urllib.error import HTTPError
        with patch.object(updater, 'build_opener') as build, \
             patch.object(updater, '_github_token', return_value=None):
            opener = build.return_value
            opener.open.return_value = self.reply(self.URL)
            self.assertEqual(updater._download(self.URL, 16), b'ok')
            self.assertIsNone(opener.open.call_args.args[0].get_header('Authorization'))
            opener.open.reset_mock()
            opener.open.side_effect = HTTPError(self.URL, 403, 'rate limit exceeded',
                                               {'X-RateLimit-Remaining': '0'}, BytesIO())
            with self.assertRaisesRegex(updater.UpdateError, 'anonymous quota'):
                updater._download(self.URL, 16)
            opener.open.assert_called_once()

    def test_authenticated_rate_limit_fails_closed_without_retry(self):
        from urllib.error import HTTPError
        for status, headers in ((403, {'X-RateLimit-Remaining': '0'}),
                                (403, {'Retry-After': '60'}), (429, {})):
            with self.subTest(status=status, headers=headers), \
                 patch.object(updater, 'build_opener') as build, \
                 patch.object(updater, '_github_token', return_value='test_token'):
                opener = build.return_value
                opener.open.side_effect = HTTPError(self.URL, status, 'denied', headers, BytesIO())
                with self.assertRaisesRegex(updater.UpdateError, 'authenticated quota'):
                    updater._download(self.URL, 16)
                opener.open.assert_called_once()

    def test_windows_tls_fallback_retains_official_authentication(self):
        import ssl
        from urllib.error import URLError
        with patch.object(updater, 'build_opener') as build, \
             patch.object(updater, '_github_token', return_value='test_token'), \
             patch.object(updater, '_download_windows_native', return_value=b'ok') as native:
            build.return_value.open.side_effect = URLError(ssl.SSLCertVerificationError(1, 'issuer'))
            with patch.object(updater.os, 'name', 'nt'):
                self.assertEqual(updater._download(self.URL, 16), b'ok')
            native.assert_called_once_with(self.URL, 16, token='test_token')

    def test_redirect_checks_host_before_request_and_drops_authorization(self):
        from urllib.request import Request
        req = Request(self.URL, headers={'Authorization': 'Bearer test_token'})
        handler = updater._GitHubRedirect()
        for url in ('https://evil.example/archive', 'http://codeload.github.com/archive',
                    'https://api.github.com.evil.example/archive'):
            with self.assertRaises(updater.UpdateError):
                handler.redirect_request(req, None, 302, 'Found', {}, url)
        redirect = handler.redirect_request(req, None, 302, 'Found', {},
                                             'https://codeload.github.com/archive?token=temporary')
        self.assertIsNone(redirect.get_header('Authorization'))

    def test_other_publisher_never_uses_credentials(self):
        from urllib.error import HTTPError
        url = 'https://api.github.com/repos/other/project/releases/latest'
        with patch.object(updater, 'build_opener') as build, \
             patch.object(updater, '_github_token') as token:
            build.return_value.open.side_effect = HTTPError(url, 404, 'private', {}, BytesIO())
            with self.assertRaises(updater.UpdateError):
                updater._download(url, 16)
            token.assert_not_called()


class UpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.files = {
            '.agentic/example.py': b'VALUE = "old"\n',
            'AGENTS.md': b'Generic project instructions\n',
            'CLAUDE.md': b'@AGENTS.md\n',
            'README.md': b'Generic user documentation\n',
        }
        self.manifest = self.make_manifest('v1.5.1', self.files)
        for name, data in self.files.items():
            self.write(name, data)
        self.write('.agentic/manifest.json', self.serialize(self.manifest))
        self.write('application/src/main.py', b'PROJECT_CODE = True\n')
        self.write('.git/config', b'[core]\n  bare = false\n')
        self.write('.agentic/local/session.json', b'{"valuable": true}\n')
        self.write('.env', b'PRIVATE_VALUE=keep_this\n')

    @staticmethod
    def serialize(value):
        return (json.dumps(value, indent=2) + '\n').encode()

    @staticmethod
    def make_manifest(tag, files):
        return {'version': 1, 'release': tag, 'build': tag[1:],
                'files': {name: digest(content) for name, content in files.items()}}

    def write(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def payload(self, tag='v1.5.2'):
        changed = {**self.files, '.agentic/example.py': b'VALUE = "new"\n'}
        manifest = self.make_manifest(tag, changed)
        contents = {name: (data, 0o644) for name, data in changed.items()}
        contents['.agentic/manifest.json'] = (self.serialize(manifest), 0o644)
        return manifest, contents

    def test_semver_and_manifest_validation(self):
        self.assertLess(updater.version('v1.5.1'), updater.version('v1.5.2'))
        for bad in ('v46', '46.0.10', 'v01.2.3', 'v1.2', 'v1.2.3-rc1'):
            with self.subTest(bad=bad), self.assertRaises(updater.UpdateError):
                updater.version(bad)
        invalid = dict(self.manifest)
        invalid['files'] = {'../steal': digest(b'x')}
        with self.assertRaises(updater.UpdateError):
            updater._validated_manifest(self.root, invalid)
        invalid['files'] = {123: digest(b'x')}
        with self.assertRaises(updater.UpdateError):
            updater._validated_manifest(self.root, invalid)

    def test_repository_explicitly_trusted_no_implicit_download(self):
        self.assertIsNone(updater.configured_repository(self.root))
        output = []
        with patch.object(updater, '_fetch_json', side_effect=AssertionError('network used')):
            self.assertEqual(updater.command(self.root, [], display=output.append), 2)
        self.assertIn('No official public', output[0])
        with self.assertRaises(updater.UpdateError):
            updater.set_repository(self.root, 'owner/repo', confirm=lambda _: 'no')
        self.assertIsNone(updater.configured_repository(self.root))
        updater.set_repository(self.root, 'owner/repo', confirm=lambda _: 'owner/repo', display=output.append)
        self.assertEqual(updater.configured_repository(self.root), 'owner/repo')
        with self.assertRaises(updater.UpdateError):
            updater.set_repository(self.root, 'owner/../repo', confirm=lambda _: '')

    def test_local_metadata_rejects_symlinked_parents(self):
        external = self.root / 'external'
        external.mkdir()
        local = self.root / '.agentic/local'
        # The updater must not follow a linked local-state parent to a
        # separate path, even if that path is writable.
        if local.is_dir():
            import shutil
            shutil.rmtree(local)
        try:
            local.symlink_to(external, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('Host does not permit symlinks')
        with self.assertRaises((ValueError, updater.UpdateError)):
            updater.store(self.root)
        self.assertFalse((external / 'update').exists())

    def test_version_check_and_24h_cache(self):
        updater.set_repository(self.root, 'owner/repo', confirm=lambda _: 'owner/repo', display=lambda _: None)
        calls = []
        def mock_fetch(url):
            calls.append(url)
            return {'tag_name': 'v1.5.2', 'body': 'one fix', 'draft': False,
                    'prerelease': False, 'published_at': '2026-11-24T00:00:00Z',
                    'html_url': 'https://github.com/owner/repo/releases/tag/v1.5.2'}
        initial = updater._check(self.root, fetch=mock_fetch, now=100_000)
        self.assertEqual(initial['tag'], 'v1.5.2')
        self.assertEqual(updater._check(self.root, fetch=mock_fetch, now=100_060), initial)
        self.assertEqual(len(calls), 1)
        self.assertEqual(updater._check(self.root, fetch=mock_fetch, now=100_000+86401)['tag'], 'v1.5.2')
        self.assertEqual(len(calls), 2)
        msg = []
        updater._show_notice(self.root, initial, display=msg.append)
        self.assertEqual(len(msg), 1)
        self.assertIn('dev update', msg[0])
        # Cache corruption must never install anything or stop a launch.
        self.write('.agentic/local/update/check.json', b'{"checked_at": "invalid", "repository": "owner/repo"}')
        with patch.object(updater.subprocess, 'Popen') as spawn:
            updater.notice(self.root)
            spawn.assert_called_once()

    def test_signed_annotated_tag_required(self):
        repo = 'publisher/gaston-agentic'
        ref = 'https://api.github.com/repos/' + repo + '/git/ref/tags/v1.5.2'
        signed = 'https://api.github.com/repos/' + repo + '/git/tags/' + 'a'*40
        def fetch(url):
            if url == ref:
                return {'object': {'type': 'tag', 'sha': 'a'*40}}
            if url == signed:
                return {'tag': 'v1.5.2', 'verification': {'verified': True, 'reason': 'valid'},
                        'object': {'type': 'commit', 'sha': 'b'*40}}
            raise AssertionError(url)
        self.assertEqual(updater.signed_release_commit(repo, 'v1.5.2', fetch=fetch), 'b'*40)
        with self.assertRaises(updater.UpdateError):
            updater.signed_release_commit(repo, 'v1.5.2', fetch=lambda _: {'object': {'type': 'commit', 'sha': 'b'*40}})
        def unsigned(url):
            result = fetch(url)
            if url == signed:
                return {**result, 'verification': {'verified': False, 'reason': 'unsigned'}}
            return result
        with self.assertRaises(updater.UpdateError):
            updater.signed_release_commit(repo, 'v1.5.2', fetch=unsigned)

    def test_release_archive_exact_hashes_and_paths(self):
        manifest, contents = self.payload()
        def archive(add=None):
            out = BytesIO()
            with zipfile.ZipFile(out, 'w') as z:
                for name, (value, _) in contents.items():
                    z.writestr('source-rev123/' + name, value)
                if add:
                    z.writestr('source-rev123/' + add[0], add[1])
            return out.getvalue()
        self.assertEqual(updater._validate_candidate(archive(), 'v1.5.2')[0], manifest)
        with self.assertRaises(updater.UpdateError):
            updater._validate_candidate(archive(), 'v1.5.3')
        with self.assertRaises(updater.UpdateError):
            updater._validate_candidate(archive(('../hijack', b'evil')), 'v1.5.2')
        with self.assertRaises(updater.UpdateError):
            updater._validate_candidate(archive(('README.MD', b'case-collision')), 'v1.5.2')
        altered = dict(contents)
        altered['README.md'] = (b'TAMPER\n', 0o644)
        with zipfile.ZipFile(BytesIO(), 'w'):
            pass
        source = contents['README.md']
        contents['README.md'] = altered['README.md']
        try:
            with self.assertRaises(updater.UpdateError):
                updater._validate_candidate(archive(), 'v1.5.2')
        finally:
            contents['README.md'] = source

    def test_confirmed_transaction_preserves_all_local_and_git(self):
        next_manifest, payload = self.payload()
        before = {name: (self.root / name).read_bytes() for name in (
            'application/src/main.py', '.git/config', '.agentic/local/session.json', '.env')}
        with patch.object(evolution, 'idle', return_value=True):
            recovery_id = updater.install(self.root, next_manifest, payload)
        self.assertTrue(recovery_id.startswith('u-'))
        self.assertEqual((self.root/'.agentic/example.py').read_text(), 'VALUE = "new"\n')
        self.assertEqual(json.loads((self.root/'.agentic/manifest.json').read_text())['release'], 'v1.5.2')
        for name, value in before.items():
            self.assertEqual((self.root / name).read_bytes(), value, name)
        self.assertEqual(updater._verify_workspace(self.root, next_manifest), next_manifest['files'])

    def test_modified_owned_file_blocks_update_without_touching_app(self):
        next_manifest, payload = self.payload()
        self.write('.agentic/example.py', b'LOCAL CUSTOMIZATION\n')
        with patch.object(evolution, 'idle', return_value=True), self.assertRaises(updater.UpdateError):
            updater.install(self.root, next_manifest, payload)
        self.assertEqual((self.root/'.agentic/example.py').read_bytes(), b'LOCAL CUSTOMIZATION\n')
        self.assertEqual((self.root/'application/src/main.py').read_bytes(), b'PROJECT_CODE = True\n')

    def test_failed_install_rolls_back_old_toolkit(self):
        import release_audit
        next_manifest, payload = self.payload()
        previous = (self.root/'.agentic/manifest.json').read_bytes()
        with patch.object(evolution, 'idle', return_value=True), patch.object(release_audit, 'audit', return_value={'status': 'fail', 'failures': ['simulated']}):
            with self.assertRaises(updater.UpdateError):
                updater.install(self.root, next_manifest, payload)
        self.assertEqual((self.root/'.agentic/example.py').read_bytes(), self.files['.agentic/example.py'])
        self.assertEqual((self.root/'.agentic/manifest.json').read_bytes(), previous)
        self.assertFalse((self.root/'.agentic/local/update/journal.json').exists())

    def test_new_release_path_collision_preserves_user_file(self):
        next_manifest, payload = self.payload()
        new_name = '.agentic/special_user_file.py'
        self.write(new_name, b'USER CONTENT MUST SURVIVE\n')
        next_manifest['files'][new_name] = digest(b'RELEASE NEW FILE\n')
        payload[new_name] = (b'RELEASE NEW FILE\n', 0o644)
        with patch.object(evolution, 'idle', return_value=True), self.assertRaises(updater.UpdateError):
            updater.install(self.root, next_manifest, payload)
        self.assertEqual((self.root/new_name).read_bytes(), b'USER CONTENT MUST SURVIVE\n')
        self.assertEqual((self.root/'.agentic/example.py').read_bytes(), self.files['.agentic/example.py'])
        self.assertFalse((updater.store(self.root)/'journal.json').exists())

    def test_recovery_refuses_modified_new_file_without_partial_restore(self):
        next_manifest, payload = self.payload()
        added = '.agentic/added.py'
        next_manifest['files'][added] = digest(b'RELEASE FILE\n')
        payload[added] = (b'RELEASE FILE\n', 0o644)
        identifier, _ = updater._backup(self.root, self.manifest['files'], next_manifest['files'],
                                        (self.root/'.agentic/manifest.json').read_bytes())
        self.write('.agentic/example.py', payload['.agentic/example.py'][0])
        self.write(added, b'USER EDITED NEW FILE\n')
        updater._put_json(updater.store(self.root) / 'journal.json', {'backup': identifier, 'target': 'v1.5.2'})
        with self.assertRaises(updater.UpdateError):
            updater.recover(self.root)
        self.assertEqual((self.root/added).read_bytes(), b'USER EDITED NEW FILE\n')
        self.assertEqual((self.root/'.agentic/example.py').read_bytes(), b'VALUE = "new"\n')
        self.assertTrue((updater.store(self.root)/'journal.json').exists())

    def test_recovery_accepts_canonical_workspace_alias(self):
        # macOS tempfile roots may arrive as /var while the OS resolves them
        # to /private/var. An aliased workspace root must not break recovery.
        with tempfile.TemporaryDirectory() as other:
            alias = Path(other) / 'workspace-alias'
            try:
                alias.symlink_to(self.root, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest('Directory symlinks not supported')
            next_manifest, payload = self.payload()
            identifier, _ = updater._backup(
                self.root, self.manifest['files'], next_manifest['files'],
                (self.root / '.agentic/manifest.json').read_bytes())
            self.write('.agentic/example.py', payload['.agentic/example.py'][0])
            updater._put_json(updater.store(self.root) / 'journal.json',
                              {'backup': identifier, 'target': 'v1.5.2'})
            self.assertTrue(updater.recover(alias))
            self.assertEqual((self.root / '.agentic/example.py').read_bytes(),
                             self.files['.agentic/example.py'])
            self.assertFalse((updater.store(self.root) / 'journal.json').exists())

    def test_interrupted_update_recovered_before_next_command(self):
        next_manifest, payload = self.payload()
        identifier, _ = updater._backup(self.root, self.manifest['files'], next_manifest['files'],
                                        (self.root/'.agentic/manifest.json').read_bytes())
        self.write('.agentic/example.py', payload['.agentic/example.py'][0])
        updater._put_json(updater.store(self.root) / 'journal.json', {'backup': identifier, 'target':'v1.5.2'})
        self.assertTrue(updater.recover(self.root))
        self.assertEqual((self.root/'.agentic/example.py').read_bytes(), self.files['.agentic/example.py'])
        self.assertFalse((updater.store(self.root)/'journal.json').exists())


if __name__ == '__main__':
    unittest.main()
