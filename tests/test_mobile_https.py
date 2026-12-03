"""Offline trust-chain and request-preservation checks for the Android adapter."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import importlib.util
import os
from pathlib import Path
import socket
import ssl
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import URLError
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mobile_https as https


class AndroidHttpsTests(unittest.TestCase):
    def setUp(self):
        self.saved_context = https._context
        https._context = None
        self.android = patch.object(https, 'is_android', return_value=True)
        self.android.start()

    def tearDown(self):
        self.android.stop()
        https._context = self.saved_context

    def test_desktop_keeps_stdlib_context_and_request_arguments(self):
        request = Request('https://example.invalid/image.png', headers={'Referer': 'https://example.invalid/'})
        explicit = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        with patch.object(https, 'is_android', return_value=False), \
                patch.object(https, '_stdlib_urlopen', return_value='response') as standard, \
                patch.object(https, '_android_context') as load:
            self.assertEqual(https.urlopen(request, b'body', 17, context=explicit), 'response')
        standard.assert_called_once_with(request, data=b'body', timeout=17, context=explicit)
        load.assert_not_called()

    def test_default_timeout_and_response_identity_are_preserved(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        response = object()
        with patch.object(https, '_android_context', return_value=context), \
                patch.object(https, '_stdlib_urlopen', return_value=response) as standard:
            self.assertIs(https.urlopen('https://example.invalid/'), response)
        standard.assert_called_once_with('https://example.invalid/', data=None,
                                         timeout=socket._GLOBAL_DEFAULT_TIMEOUT, context=context)

    def test_packaged_public_roots_enable_required_chain_and_hostname_checks(self):
        context = https._android_context()
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        self.assertGreater(context.cert_store_stats()['x509_ca'], 0)
        self.assertIs(https._android_context(), context)

    def test_parallel_requests_initialize_trust_exactly_once(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        def create():
            time.sleep(.015)
            return context
        with patch.object(https, '_build_context', side_effect=create) as load, \
                patch.object(https, '_stdlib_urlopen', return_value='response') as standard:
            with ThreadPoolExecutor(max_workers=16) as executor:
                responses = list(executor.map(lambda _: https.urlopen('https://example.invalid/', timeout=9), range(64)))
        self.assertEqual(responses, ['response'] * 64)
        load.assert_called_once()
        self.assertEqual(standard.call_count, 64)
        self.assertTrue(all(call.kwargs['context'] is context for call in standard.call_args_list))

    def test_explicit_verified_context_is_not_replaced(self):
        explicit = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        with patch.object(https, '_android_context') as load, \
                patch.object(https, '_stdlib_urlopen') as standard:
            https.urlopen('https://example.invalid/', context=explicit)
        self.assertIs(standard.call_args.kwargs['context'], explicit)
        load.assert_not_called()

    def test_android_rejects_disabled_chain_or_hostname_checks(self):
        unverified = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        unverified.check_hostname = False
        unverified.verify_mode = ssl.CERT_NONE
        hostname_disabled = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        hostname_disabled.check_hostname = False
        for context in (unverified, hostname_disabled):
            with self.subTest(mode=context.verify_mode), \
                    patch.object(https, '_stdlib_urlopen') as standard:
                with self.assertRaisesRegex(ssl.SSLError, https.UNSAFE_CONTEXT_ERROR):
                    https.urlopen('https://example.invalid/', context=context)
                standard.assert_not_called()

    def test_missing_ca_dependency_fails_without_opening_an_unverified_connection(self):
        with patch.dict(sys.modules, certifi=None), patch.object(https, '_stdlib_urlopen') as standard:
            with self.assertRaisesRegex(ssl.SSLError, https.CA_RESOURCE_ERROR):
                https.urlopen('https://example.invalid/')
        standard.assert_not_called()
        self.assertIsNone(https._context)

    def test_missing_empty_or_invalid_ca_bundle_fails_closed(self):
        import certifi
        with tempfile.TemporaryDirectory(prefix='pawchive_tls_invalid_') as folder:
            root = Path(folder)
            (root/'empty.pem').touch()
            (root/'invalid.pem').write_text('not a certificate', encoding='utf-8')
            for name in ('missing.pem', 'empty.pem', 'invalid.pem'):
                with self.subTest(name=name), patch.object(certifi, 'where', return_value=str(root/name)), \
                        patch.object(https, '_stdlib_urlopen') as standard:
                    with self.assertRaisesRegex(ssl.SSLError, https.CA_RESOURCE_ERROR):
                        https.urlopen('https://example.invalid/')
                    standard.assert_not_called()
                    self.assertIsNone(https._context)

    def test_failed_context_initialization_can_retry_without_partial_cache(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        with patch.object(https, '_build_context', side_effect=[ssl.SSLError('unavailable'), context]) as load, \
                patch.object(https, '_stdlib_urlopen', return_value='response'):
            with self.assertRaises(ssl.SSLError):
                https.urlopen('https://example.invalid/')
            self.assertIsNone(https._context)
            self.assertEqual(https.urlopen('https://example.invalid/'), 'response')
        self.assertEqual(load.call_count, 2)
        self.assertIs(https._context, context)

    def test_p4a_linux_and_cpython_android_are_detected_without_importing_qt(self):
        self.android.stop()
        with patch.object(https.sys, 'platform', 'android'), patch.dict(os.environ, {}, clear=True):
            self.assertTrue(https.is_android())
        with patch.object(https.sys, 'platform', 'linux'), \
                patch.dict(os.environ, {'ANDROID_ARGUMENT': '/data/user/0/app/files'}, clear=True):
            self.assertTrue(https.is_android())
        with patch.object(https.sys, 'platform', 'linux'), \
                patch.object(https.sys, 'getandroidapilevel', return_value=31, create=True), \
                patch.dict(os.environ, {}, clear=True):
            self.assertTrue(https.is_android())


@unittest.skipUnless(importlib.util.find_spec('cryptography'), 'Local TLS fixture generation uses cryptography')
class LocalTlsVerificationTests(unittest.TestCase):
    """Use a temporary CA/key and loopback only; never contact the website."""
    @classmethod
    def setUpClass(cls):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
        from http.server import BaseHTTPRequestHandler, HTTPServer
        cls.temp = tempfile.TemporaryDirectory(prefix='pawchive_tls_local_')
        root = Path(cls.temp.name)
        ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        now = datetime.now(timezone.utc)
        issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Pawchive temporary test root')])
        ca = (x509.CertificateBuilder().subject_name(issuer).issuer_name(issuer)
            .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now-timedelta(days=1)).not_valid_after(now+timedelta(days=2))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                key_encipherment=False, data_encipherment=False, key_agreement=False,
                key_cert_sign=True, crl_sign=True, encipher_only=None, decipher_only=None), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
        cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'localhost')]))
            .issuer_name(issuer).public_key(server_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now-timedelta(days=1)).not_valid_after(now+timedelta(days=2))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName('localhost')]), critical=False)
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                key_encipherment=True, data_encipherment=False, key_agreement=False,
                key_cert_sign=False, crl_sign=False, encipher_only=None, decipher_only=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(server_key.public_key()), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
        cls.ca_path = root/'ca.pem'
        cls.ca_path.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
        cert_path, key_path = root/'server.pem', root/'server.key'
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(server_key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                data = b'verified local response'
                self.send_response(200)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            def log_message(self, *_):
                pass
        cls.server = HTTPServer(('127.0.0.1', 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert_path, key_path)
        cls.server.socket = context.wrap_socket(cls.server.socket, server_side=True)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        cls.temp.cleanup()

    def setUp(self):
        self.saved_context = https._context
        https._context = None
        self.android = patch.object(https, 'is_android', return_value=True)
        self.android.start()
        self.proxy = patch.dict(os.environ, {'NO_PROXY': 'localhost,127.0.0.1', 'no_proxy': 'localhost,127.0.0.1'})
        self.proxy.start()

    def tearDown(self):
        self.proxy.stop()
        self.android.stop()
        https._context = self.saved_context

    def test_android_request_succeeds_with_the_selected_trusted_ca(self):
        import certifi
        with patch.object(certifi, 'where', return_value=str(self.ca_path)):
            with https.urlopen(f'https://localhost:{self.server.server_port}/', timeout=5) as response:
                self.assertEqual(response.read(), b'verified local response')
        self.assertTrue(https._context.check_hostname)
        self.assertEqual(https._context.verify_mode, ssl.CERT_REQUIRED)

    def test_unknown_issuer_is_rejected_without_insecure_retry(self):
        with self.assertRaises(URLError) as caught:
            https.urlopen(f'https://localhost:{self.server.server_port}/', timeout=5)
        self.assertIsInstance(caught.exception.reason, ssl.SSLCertVerificationError)

    def test_trusted_ca_does_not_disable_hostname_validation(self):
        import certifi
        with patch.object(certifi, 'where', return_value=str(self.ca_path)):
            with self.assertRaises(URLError) as caught:
                https.urlopen(f'https://127.0.0.1:{self.server.server_port}/', timeout=5)
        self.assertIsInstance(caught.exception.reason, ssl.SSLCertVerificationError)


if __name__ == '__main__':
    unittest.main()
