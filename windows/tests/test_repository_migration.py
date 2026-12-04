"""Offline regression coverage for the pinned GitHub repository rename boundary."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import requests
import github_repository as repository
import ota_update as ota
import update_checker as updates
from test_ota_update import Response as AssetResponse, executable, release as ota_release
from test_update_checker import Response as MetadataResponse, release_payload


OLD = 'Pawchive-Downloader'
NEW = 'XphOS'
TAG = 'Windows-v1.5.2'
PINNED_LATEST = 'https://api.github.com/repositories/1439447592/releases/latest'
PINNED_LIST = 'https://api.github.com/repositories/1439447592/releases?per_page=20'


def page(slug=NEW, tag=TAG):
    return f'https://github.com/316824/{slug}/releases/tag/{tag}'


def asset(slug=NEW, tag=TAG, name='XphOS.exe'):
    return f'https://github.com/316824/{slug}/releases/download/{tag}/{name}'


def api(slug=NEW, *, listing=False):
    suffix = 'releases?per_page=20' if listing else 'releases/latest'
    return f'https://api.github.com/repos/316824/{slug}/{suffix}'


def metadata(value):
    return MetadataResponse(body=json.dumps(value).encode('utf-8'))


def desktop(tag=TAG, slug=NEW, **overrides):
    return release_payload(tag, html_url=page(slug, tag), **overrides)


def android(tag='Android-v99.0.0'):
    return release_payload(tag, html_url=page(NEW, tag))


class OfflineTestCase(unittest.TestCase):
    def setUp(self):
        guard = patch.object(requests.sessions.Session, 'request',
            side_effect=AssertionError('Repository migration tests must never use the network'))
        guard.start()
        self.addCleanup(guard.stop)

    def assert_metadata_requests(self, get, urls):
        self.assertEqual([call.args[0] for call in get.call_args_list], urls)
        for call in get.call_args_list:
            self.assertFalse(call.kwargs['allow_redirects'])
            self.assertTrue(call.kwargs['stream'])
            self.assertEqual(call.kwargs['timeout'], 3)
            self.assertNotIn('Authorization', call.kwargs['headers'])


class RepositoryBoundaryTests(OfflineTestCase):
    def test_repository_identity_is_pinned_before_any_slug_redirect(self):
        self.assertEqual(repository.REPOSITORY_ID, 1439447592)
        self.assertEqual(repository.LATEST_API, PINNED_LATEST)
        self.assertEqual(repository.RELEASES_API, PINNED_LIST)
        self.assertEqual(updates.LATEST_RELEASE_API, PINNED_LATEST)

    def test_release_metadata_and_assets_accept_both_aliases_independently(self):
        for page_slug in (OLD, NEW):
            for asset_slug in (OLD, NEW):
                with self.subTest(page_slug=page_slug, asset_slug=asset_slug):
                    url = asset(asset_slug)
                    parsed = updates.parse_release(desktop(slug=page_slug, assets=[dict(
                        name='XphOS.exe', browser_download_url=url, size=1024,
                        digest='sha256:'+'a'*64)]))
                    self.assertIsNotNone(parsed)
                    self.assertEqual(parsed.url, page(page_slug))
                    self.assertEqual(parsed.tag, TAG)
                    self.assertEqual(parsed.assets, (updates.ReleaseAsset(
                        'XphOS.exe', url, 1024, 'sha256:'+'a'*64),))
                    self.assertTrue(ota.safe_asset_url(url, TAG, 'XphOS.exe'))

    def test_release_page_rejects_untrusted_authorities_and_encoded_paths(self):
        valid = page()
        rejected = [
            valid.replace('https:', 'http:'),
            valid.replace('github.com', 'github.com.evil.test'),
            valid.replace('github.com', 'github.com@evil.test'),
            valid.replace('github.com', 'evil@github.com'),
            valid.replace('github.com', 'github.com:443'),
            valid.replace('/316824/', '/someone/'),
            valid.replace('/XphOS/', '/XphOS-fork/'),
            valid.replace('/XphOS/', '/XphOS/%2e%2e/'),
            valid.replace(TAG, '%2e%2e'),
            valid+'%2f..', valid+'%5c..', valid+'%0a', valid+'%00',
            valid+'%7f', valid+'\n', valid+'\t', valid+'\x7f',
            valid+'?download=1', valid+'#fragment', valid+'/extra',
        ]
        for url in rejected:
            with self.subTest(url=url):
                self.assertIsNone(repository.release_page(url))
                self.assertIsNone(updates.safe_release_url(url))
        self.assertIsNone(updates.safe_release_url(valid, 'Windows-v1.5.3'))

    def test_asset_filters_reject_wrong_identity_filename_and_path_encodings(self):
        valid = asset()
        rejected = [
            valid.replace('https:', 'http:'),
            valid.replace('github.com', 'github.com.evil.test'),
            valid.replace('github.com', 'github.com@evil.test'),
            valid.replace('github.com', 'user@github.com'),
            valid.replace('github.com', 'github.com:443'),
            valid.replace('/316824/', '/other/'),
            valid.replace('/XphOS/', '/unrelated/'),
            valid.replace('/XphOS/', '/XphOS/%2e%2e/'),
            valid.replace(TAG, '%2e%2e'),
            valid.replace(TAG, TAG+'%2f..'),
            valid.replace(TAG, 'Windows-v1.5.3'),
            valid.replace('XphOS.exe', 'other.exe'),
            valid.replace('XphOS.exe', '%2e%2e'),
            valid.replace('XphOS.exe', 'XphOS%2f.exe'),
            valid.replace('XphOS.exe', 'XphOS%5c.exe'),
            valid.replace('XphOS.exe', 'XphOS%3a.exe'),
            valid+'%00', valid+'%0a', valid+'%7f', valid+'\r',
            valid+'\x7f', valid+'?token=untrusted', valid+'#fragment',
        ]
        for url in rejected:
            with self.subTest(url=url):
                self.assertIsNone(updates.safe_asset_url(url, TAG, 'XphOS.exe'))
                self.assertFalse(ota.safe_asset_url(url, TAG, 'XphOS.exe'))
        parsed = updates.parse_release(desktop(assets=[
            dict(name='XphOS.exe', browser_download_url=url, size=1024)
            for url in rejected]+[dict(name='XphOS.exe', browser_download_url=valid, size=1024)]))
        self.assertEqual([item.url for item in parsed.assets], [valid])

    def test_api_gate_accepts_only_pinned_id_aliases_and_matching_operation(self):
        for url in (PINNED_LATEST, api(OLD), api(NEW), api('xphos')):
            self.assertEqual(repository.api_url(url), url)
            self.assertIsNone(repository.api_url(url, listing=True))
        for url in (PINNED_LIST, api(OLD, listing=True), api(NEW, listing=True)):
            self.assertEqual(repository.api_url(url, listing=True), url)
            self.assertIsNone(repository.api_url(url))
        rejected = [
            PINNED_LATEST.replace('1439447592', '1439447593'),
            api().replace('/316824/', '/other/'),
            api().replace('/XphOS/', '/unrelated/'),
            api().replace('api.github.com', 'api.github.com.evil.test'),
            api().replace('api.github.com', 'api.github.com@evil.test'),
            api().replace('api.github.com', 'user@api.github.com'),
            api().replace('api.github.com', 'api.github.com:443'),
            api().replace('https:', 'http:'),
            api().replace('/XphOS/', '/XphOS/%2e%2e/'),
            api().replace('/XphOS/', '/XphOS%2freleases/'),
            api()+'%0a', api()+'\n', api()+'#fragment', api()+'?page=1',
        ]
        for url in rejected:
            with self.subTest(url=url):
                self.assertIsNone(repository.api_url(url))
        for query in ('?per_page=100', '?per_page=20&page=2', '?page=1&per_page=20'):
            self.assertIsNone(repository.api_url(api().removesuffix('/latest')+query, listing=True))


class MetadataMigrationTests(OfflineTestCase):
    def test_numeric_old_new_and_numeric_redirects_close_every_response(self):
        for destination in (api(OLD), api(NEW)):
            with self.subTest(destination=destination):
                location = destination.removeprefix('https://api.github.com') if destination == api(NEW) else destination
                responses = [MetadataResponse(status=301, headers={'Location': location}),
                    MetadataResponse(status=307, headers={'Location': PINNED_LATEST}),
                    metadata(desktop())]
                # The initial named endpoint is a supported injected caller; it
                # may migrate to another alias and finally the pinned numeric URL.
                initial = api(NEW if destination == api(OLD) else OLD)
                with patch.object(updates, 'LATEST_RELEASE_API', initial), \
                     patch.object(updates.requests, 'get', side_effect=responses) as get:
                    parsed = updates.fetch_latest_release()
                self.assertEqual(parsed.tag, TAG)
                self.assert_metadata_requests(get, [initial, destination, PINNED_LATEST])
                self.assertTrue(all(response.closed for response in responses))

    def test_all_redirect_statuses_can_reach_success_on_sixth_and_final_get(self):
        urls = [PINNED_LATEST, api(OLD), api(NEW), api('pawchive-downloader'),
                api('xphos'), api('XPHOS')]
        responses = [MetadataResponse(status=status, headers={'Location': target})
            for status, target in zip((301, 302, 303, 307, 308), urls[1:])]
        responses.append(metadata(desktop(slug=OLD)))
        with patch.object(updates.requests, 'get', side_effect=responses) as get:
            parsed = updates.fetch_latest_release()
        self.assertEqual(parsed.url, page(OLD))
        self.assert_metadata_requests(get, urls)
        self.assertTrue(all(response.closed for response in responses))

    def test_invalid_redirect_target_is_never_requested(self):
        rejected = [
            PINNED_LATEST.replace('1439447592', '1439447593'),
            api().replace('/316824/', '/other/'),
            api().replace('/XphOS/', '/another/'),
            api().replace('api.github.com', 'api.github.com.evil.test'),
            api().replace('api.github.com', 'user@api.github.com'),
            api().replace('api.github.com', 'api.github.com:443'),
            api().replace('/XphOS/', '/XphOS/%2e%2e/'),
            api()+'%0a', api(listing=True), page(), '',
        ]
        for target in rejected:
            with self.subTest(target=target):
                response = MetadataResponse(status=302, headers={'Location': target})
                with patch.object(updates.requests, 'get', return_value=response) as get:
                    self.assertIsNone(updates.fetch_latest_release())
                self.assert_metadata_requests(get, [PINNED_LATEST])
                self.assertTrue(response.closed)

    def test_raw_control_characters_in_redirect_locations_are_rejected_before_join(self):
        for control in ('\r', '\n', '\t', '\x00', '\x7f'):
            with self.subTest(control=repr(control)):
                response = MetadataResponse(status=302, headers={'Location': control+api()})
                with patch.object(updates.requests, 'get', return_value=response) as get:
                    self.assertIsNone(updates.fetch_latest_release())
                self.assertEqual(get.call_count, 1)
                self.assertTrue(response.closed)

    def test_redirect_cycle_stops_without_retry_or_platform_fallback(self):
        responses = [MetadataResponse(status=302, headers={'Location': api(OLD)}),
                     MetadataResponse(status=308, headers={'Location': PINNED_LATEST})]
        with patch.object(updates.requests, 'get', side_effect=responses) as get:
            self.assertIsNone(updates.fetch_latest_release())
        self.assert_metadata_requests(get, [PINNED_LATEST, api(OLD)])
        self.assertTrue(all(response.closed for response in responses))

    def test_cancellation_after_response_close_prevents_redirect_or_platform_fallback(self):
        responses = [MetadataResponse(status=302, headers={'Location': api(NEW)}), metadata(android())]
        for response in responses:
            with self.subTest(response=response):
                stopped = [False]
                original_close = response.close
                def closed():
                    original_close()
                    stopped[0] = True
                response.close = closed
                with patch.object(updates.requests, 'get', return_value=response) as get:
                    self.assertIsNone(updates.fetch_latest_release(interrupted=lambda: stopped[0]))
                self.assert_metadata_requests(get, [PINNED_LATEST])
                self.assertTrue(response.closed)

    def test_http_json_and_transport_failures_never_try_alias_or_android_fallback(self):
        failures = [MetadataResponse(status=status) for status in (403, 404, 429, 500)]
        failures += [MetadataResponse(body=b'not json'), metadata([]),
                     metadata(desktop(prerelease=True)),
                     MetadataResponse(headers={'Content-Type': 'text/html'})]
        for response in failures:
            with self.subTest(response=response):
                with patch.object(updates.requests, 'get', return_value=response) as get:
                    self.assertIsNone(updates.fetch_latest_release())
                self.assert_metadata_requests(get, [PINNED_LATEST])
                self.assertTrue(response.closed)
        redirect = MetadataResponse(status=301, headers={'Location': api(NEW)})
        with patch.object(updates.requests, 'get', side_effect=[redirect, requests.Timeout('offline')]) as get:
            self.assertIsNone(updates.fetch_latest_release())
        self.assert_metadata_requests(get, [PINNED_LATEST, api(NEW)])
        self.assertTrue(redirect.closed)

    def test_android_latest_selects_highest_stable_windows_release_in_first_twenty(self):
        candidates = [desktop('Windows-v1.9.9'), android(),
            desktop('Windows-v1.99.0', draft=True),
            desktop('Windows-v1.98.0', prerelease=True),
            desktop('Windows-v1.97.0-rc.1'),
            desktop('Windows-v1.10.0', slug=OLD),
            release_payload('Windows-v1.96.0', html_url='https://github.com/other/XphOS/releases/tag/Windows-v1.96.0')]
        candidates += [android('Android-v2.0.0')]*(20-len(candidates))
        candidates.append(desktop('Windows-v9.0.0'))
        responses = [metadata(android()), metadata(candidates)]
        with patch.object(updates.requests, 'get', side_effect=responses) as get:
            parsed = updates.fetch_latest_release()
        self.assertEqual(parsed.tag, 'Windows-v1.10.0')
        self.assertEqual(parsed.url, page(OLD, 'Windows-v1.10.0'))
        self.assert_metadata_requests(get, [PINNED_LATEST, PINNED_LIST])
        self.assertTrue(all(response.closed for response in responses))

    def test_android_listing_can_follow_only_matching_alias_listing_redirects(self):
        responses = [metadata(android()), MetadataResponse(status=301,
            headers={'Location': api(OLD, listing=True)}), MetadataResponse(status=308,
            headers={'Location': api(NEW, listing=True)}), metadata([desktop()])]
        with patch.object(updates.requests, 'get', side_effect=responses) as get:
            self.assertEqual(updates.fetch_latest_release().tag, TAG)
        self.assert_metadata_requests(get, [PINNED_LATEST, PINNED_LIST,
            api(OLD, listing=True), api(NEW, listing=True)])
        self.assertTrue(all(response.closed for response in responses))

    def test_android_listing_failure_and_invalid_candidates_never_retry(self):
        for failure in (MetadataResponse(status=429), MetadataResponse(body=b'invalid'),
                        metadata({}), metadata([android(), desktop(draft=True)]),
                        MetadataResponse(status=302, headers={'Location': api(NEW)})):
            with self.subTest(failure=failure):
                latest = metadata(android())
                with patch.object(updates.requests, 'get', side_effect=[latest, failure]) as get:
                    self.assertIsNone(updates.fetch_latest_release())
                self.assert_metadata_requests(get, [PINNED_LATEST, PINNED_LIST])
                self.assertTrue(latest.closed and failure.closed)

    def test_six_request_budget_is_shared_with_android_listing_redirects(self):
        latest_urls = [PINNED_LATEST, api(OLD), api(NEW), api('pawchive-downloader'), api('xphos')]
        responses = [MetadataResponse(status=301, headers={'Location': url}) for url in latest_urls[1:]]
        responses += [metadata(android()), MetadataResponse(status=302,
            headers={'Location': api(NEW, listing=True)})]
        with patch.object(updates.requests, 'get', side_effect=responses) as get:
            self.assertIsNone(updates.fetch_latest_release())
        self.assert_metadata_requests(get, latest_urls+[PINNED_LIST])
        self.assertTrue(all(response.closed for response in responses))

    def test_latest_using_all_six_requests_cannot_start_android_listing(self):
        urls = [PINNED_LATEST, api(OLD), api(NEW), api('pawchive-downloader'), api('xphos'), api('XPHOS')]
        responses = [MetadataResponse(status=301, headers={'Location': url}) for url in urls[1:]]
        responses.append(metadata(android()))
        with patch.object(updates.requests, 'get', side_effect=responses) as get:
            self.assertIsNone(updates.fetch_latest_release())
        self.assert_metadata_requests(get, urls)
        self.assertTrue(all(response.closed for response in responses))


class OtaMigrationTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.temp = tempfile.TemporaryDirectory(prefix='repository_migration_')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        gettemp = patch.object(ota.tempfile, 'gettempdir', return_value=str(self.root))
        gettemp.start()
        self.addCleanup(gettemp.stop)

    def assert_no_stage(self):
        self.assertEqual(list(self.root.glob(ota.PREFIX+'*')), [])

    def test_old_and_new_assets_can_redirect_across_aliases_then_to_signed_cdn(self):
        content = executable()
        expected = hashlib.sha256(content).hexdigest()
        for initial, destination in ((OLD, NEW), (NEW, OLD)):
            with self.subTest(initial=initial, destination=destination):
                item = ota_release(content, tag=TAG)
                package = item.assets[0]
                package.url = asset(initial, name=package.name)
                renamed = asset(destination, name=package.name)
                location = renamed.removeprefix('https://github.com') if initial == NEW else renamed
                cdn = 'https://release-assets.githubusercontent.com/github-production-release-asset/id?token=signed'
                responses = [AssetResponse(status=301, headers={'Location': location}),
                    AssetResponse(status=302, headers={'Location': cdn}), AssetResponse(content)]
                with patch.object(ota.requests, 'get', side_effect=responses) as get:
                    staged = ota.stage_release(item)
                try:
                    self.assertEqual(staged.exe.read_bytes(), content)
                    self.assertEqual(staged.sha256, expected)
                    self.assertEqual([call.args[0] for call in get.call_args_list], [package.url, renamed, cdn])
                    self.assertTrue(all(response.closed for response in responses))
                    self.assertTrue(all(not call.kwargs['allow_redirects'] for call in get.call_args_list))
                finally:
                    self.assertTrue(ota.cleanup_staged(staged))
                self.assert_no_stage()

    def test_sidecar_and_package_can_use_different_repository_aliases(self):
        content = executable()
        for package_slug, sidecar_slug in ((OLD, NEW), (NEW, OLD)):
            with self.subTest(package_slug=package_slug, sidecar_slug=sidecar_slug):
                item = ota_release(content, digest=False, tag=TAG)
                package = item.assets[0]
                package.url = asset(package_slug, name=package.name)
                checksum = (hashlib.sha256(content).hexdigest()+'  '+package.name+'\n').encode()
                sidecar = NS(name=package.name+'.sha256',
                    url=asset(sidecar_slug, name=package.name+'.sha256'), size=len(checksum), digest='')
                item.assets += (sidecar,)
                responses = [AssetResponse(checksum), AssetResponse(content)]
                with patch.object(ota.requests, 'get', side_effect=responses) as get:
                    staged = ota.stage_release(item)
                try:
                    self.assertEqual(staged.sha256, hashlib.sha256(content).hexdigest())
                    self.assertEqual([call.args[0] for call in get.call_args_list], [sidecar.url, package.url])
                    self.assertTrue(all(response.closed for response in responses))
                finally:
                    self.assertTrue(ota.cleanup_staged(staged))

    def test_other_repository_changed_tag_or_filename_is_rejected_even_after_cdn(self):
        item = ota_release(executable(), tag=TAG)
        name = item.assets[0].name
        targets = [asset(NEW, name=name).replace('/316824/', '/other/'),
            asset('unrelated', name=name), asset(NEW, 'Windows-v1.5.3', name),
            asset(NEW, name='XphOS.exe'),
            asset(NEW, name=name).replace('github.com', 'github.com:443'),
            asset(NEW, name=name).replace('github.com', 'user@github.com')]
        cdn = 'https://release-assets.githubusercontent.com/asset?token=signed'
        for target in targets:
            with self.subTest(target=target):
                responses = [AssetResponse(status=302, headers={'Location': cdn}),
                    AssetResponse(status=302, headers={'Location': target})]
                with patch.object(ota.requests, 'get', side_effect=responses) as get:
                    with self.assertRaises(ota.UpdateError):
                        ota.stage_release(item)
                self.assertEqual([call.args[0] for call in get.call_args_list], [item.assets[0].url, cdn])
                self.assertTrue(all(response.closed for response in responses))
                self.assert_no_stage()

    def test_untrusted_cdn_authorities_and_raw_control_locations_are_not_requested(self):
        cdn = 'https://release-assets.githubusercontent.com/asset?token=signed'
        targets = [cdn.replace('https:', 'http:'),
            cdn.replace('release-assets.githubusercontent.com', 'release-assets.githubusercontent.com.evil.test'),
            cdn.replace('release-assets.githubusercontent.com', 'user@release-assets.githubusercontent.com'),
            cdn.replace('release-assets.githubusercontent.com', 'release-assets.githubusercontent.com:443'),
            cdn+'#fragment']
        targets += [control+cdn for control in ('\r', '\n', '\t', '\x00', '\x7f')]
        targets += [cdn.replace('/asset', '/as'+control+'set') for control in ('\r', '\n', '\t', '\x00', '\x7f')]
        for target in targets:
            with self.subTest(target=target):
                response = AssetResponse(status=302, headers={'Location': target})
                with patch.object(ota.requests, 'get', return_value=response) as get:
                    with self.assertRaises(ota.UpdateError):
                        ota.stage_release(ota_release(executable(), tag=TAG))
                self.assertEqual(get.call_count, 1)
                self.assertTrue(response.closed)
                self.assert_no_stage()

    def test_six_redirect_hops_fail_closed_and_remove_partial_stage(self):
        item = ota_release(executable(), tag=TAG)
        target = asset(NEW, name=item.assets[0].name)
        responses = [AssetResponse(status=302, headers={'Location': target}) for _ in range(6)]
        with patch.object(ota.requests, 'get', side_effect=responses) as get:
            with self.assertRaises(ota.UpdateError):
                ota.stage_release(item)
        self.assertEqual(get.call_count, 6)
        self.assertTrue(all(response.closed for response in responses))
        self.assert_no_stage()

    def test_redirected_package_still_requires_original_digest(self):
        item = ota_release(executable(), tag=TAG)
        item.assets[0].digest = 'sha256:'+'0'*64
        responses = [AssetResponse(status=301, headers={'Location': asset(NEW, name=item.assets[0].name)}),
            AssetResponse(executable())]
        with patch.object(ota.requests, 'get', side_effect=responses):
            with self.assertRaisesRegex(ota.UpdateError, 'SHA256'):
                ota.stage_release(item)
        self.assertTrue(all(response.closed for response in responses))
        self.assert_no_stage()


if __name__ == '__main__':
    unittest.main()
