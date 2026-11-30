from datetime import date, datetime, timezone
from email.message import Message
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.error import HTTPError, URLError

from fx_system.murphy_report import _official_fundamentals
from fx_system import official_economic_sources as sources
from fx_system.official_economic_collection import (
    FORBIDDEN_COOLDOWN, PATH, RETRY_DELAY, SCHEMA, _attempt_due, for_pair, load, prepare,
)
from fx_system.economic_calendar_collection import _json, _write


class OfficialEconomicTests(unittest.TestCase):
    def test_http_403_cooldown_reads_existing_records_across_utc_days(self):
        now = int(datetime(2026, 11, 30, 6, 50, tzinfo=timezone.utc).timestamp())
        rejected = {'status': 'unavailable', 'attempt_day': '2026-11-30', 'attempt_count': 2,
                    'attempted_at_utc': now, 'failure': {'reason': 'http', 'http_status': 403,
                                                         'retryable': False, 'stage': 'primary'}}
        self.assertFalse(_attempt_due(rejected, '2026-11-30', now + 3600))
        self.assertFalse(_attempt_due(rejected, '2026-12-01', now + 86400))
        self.assertFalse(_attempt_due(rejected, '2026-12-07', now + FORBIDDEN_COOLDOWN - 1))
        self.assertTrue(_attempt_due(rejected, '2026-12-07', now + FORBIDDEN_COOLDOWN))
        self.assertTrue(_attempt_due({**rejected, 'status': 'saved'}, '2026-12-01', now + 86400))
        self.assertTrue(_attempt_due({**rejected, 'failure': {'reason': 'http', 'http_status': 503}},
                                     '2026-12-01', now + 86400))

    def test_daily_refresh_falls_back_without_advancing_success_clock(self):
        now = int(datetime(2026, 1, 5, 2, tzinfo=timezone.utc).timestamp())
        rate_data = (
            b'FREQ,REF_AREA,UNIT_MEASURE,UNIT_MULT,OBS_STATUS,TIME_PERIOD,OBS_VALUE\n'
            b'D,AU,368,0,A,2026-01-05,4.1\n'
            b'D,NZ,368,0,A,2026-01-05,3.25\n'
            b'D,US,368,0,A,2026-01-05,3.875\n'
        )
        xml = (b'<rss><channel><item><title>Federal Reserve issues FOMC statement</title>'
               b'<link>https://www.federalreserve.gov/newsevents/example.htm</link>'
               b'<pubDate>Fri, 02 Jan 2026 15:00:00 GMT</pubDate></item></channel></rss>')
        attempted = []

        def fetch(url):
            attempted.append(url)
            if url == sources.BIS:
                return rate_data
            if url == sources.POLICY['USD']:
                return xml
            raise OSError('private transport detail')

        def unavailable(url):
            raise TimeoutError('private transport detail')

        with TemporaryDirectory() as folder:
            root = Path(folder)
            prepare(root, clock=lambda: now, fetch=fetch, persist=lambda *args: None)
            self.assertEqual(len(set(attempted)), len(attempted))
            self.assertTrue(all('financecalendar' not in url for url in attempted))
            saved = load(root)
            self.assertEqual(saved['policy:USD']['data']['date'], '2026-01-02')
            pair = for_pair(saved, 'AUDNZD', now + 1)
            self.assertEqual(pair['difference'], {'date': '2026-01-05', 'points': '0.85'})
            self.assertNotIn('difference', for_pair(saved, 'AUDUSD', now + 1))
            prepare(root, clock=lambda: now + 10, fetch=lambda _: self.fail('duplicate fetch'),
                    persist=lambda *args: self.fail('duplicate write'))
            prepare(root, clock=lambda: now + 86400, fetch=unavailable, persist=lambda *args: None)
            pair = for_pair(load(root), 'AUDNZD', now + 86401)
            self.assertEqual(pair['rates']['AUD']['observed_at_utc'], now)
            self.assertEqual(pair['rates']['AUD']['status'], 'unavailable')
            self.assertNotIn('difference', pair)
            text = _official_fundamentals(pair, 'AUDNZD')
            self.assertIn('今回取得失敗・最終成功', text)
            self.assertIn('比較可能な金利差は未確認', text)
            self.assertNotIn('private transport detail', (root / PATH).read_text())

    def test_calendar_respects_dst_and_never_invents_time_for_meetings(self):
        def body(stamp):
            return (f'BEGIN:VCALENDAR\nBEGIN:VEVENT\nDTSTART;TZID=US-Eastern:{stamp}\n'
                    'SUMMARY:Consumer Price Index\nEND:VEVENT\nEND:VCALENDAR\n').encode()

        for local, expected in [('20260108T083000', 13), ('20260708T083000', 12)]:
            day = datetime.strptime(local[:8], '%Y%m%d').date()
            event, = sources.calendar(body(local), 'BLS', day)
            self.assertEqual(datetime.fromtimestamp(event['scheduled_at_utc'], timezone.utc).hour, expected)
        event, = sources.calendar(
            b'<dt>17/12/2026</dt><dd>Governing Council of the ECB: monetary policy meeting in Frankfurt (Day 2)',
            'ECB', date(2026, 12, 1))
        self.assertIsNone(event['scheduled_at_utc'])

    def test_same_day_retry_is_bounded_and_only_repeats_transient_sources(self):
        day = '2026-01-05'
        now = int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp())
        calendars = sources.CALENDARS
        bls, rbnz, boc = (calendars[name][1] for name in ('BLS', 'RBNZ', 'BoC'))
        link = 'https://www.rbnz.govt.nz/news-and-events/how-we-release-information/ocr-decision-dates-example'
        official = {
            key: {'status': 'saved', 'attempt_day': day}
            for key in ['rates', *('policy:' + c for c in sources.POLICY),
                        *('calendar:' + n for n in calendars)]
        }
        # Model the three old production records that had no error metadata.
        for key in ('calendar:RBNZ', 'calendar:BLS', 'policy:NZD'):
            official[key] = {'status': 'unavailable', 'attempt_day': day}
        official.pop('calendar:BoC')
        requested = []

        def fetch(url):
            requested.append(url)
            if url == rbnz:
                return f'<a href="{link.removeprefix('https://www.rbnz.govt.nz')}">Upcoming OCR announcements</a>'.encode()
            if url == link:
                raise URLError(TimeoutError('sensitive transport error'))
            if url == boc:
                raise TimeoutError('timeout')
            if url == bls:
                raise HTTPError(url, 403, 'sensitive title', Message(), io.BytesIO(b'error page'))
            return b'unexpected policy format'

        with TemporaryDirectory() as folder:
            root = Path(folder)
            _write(root / PATH, _json({'schema': SCHEMA, 'sources': official}))
            prepare(root, clock=lambda: now, fetch=fetch, persist=lambda *args: None)
            self.assertCountEqual(requested, [sources.POLICY['NZD'], rbnz, link, boc, bls])
            observed = load(root)
            self.assertEqual(observed['calendar:RBNZ']['failure'],
                             {'reason': 'timeout', 'retryable': True, 'stage': 'linked'})
            self.assertEqual(observed['calendar:BLS']['failure'],
                             {'reason': 'http', 'http_status': 403, 'retryable': False, 'stage': 'primary'})
            self.assertEqual(observed['policy:NZD']['failure']['reason'], 'invalid_response')
            self.assertNotIn('sensitive', (root / PATH).read_text())
            requested.clear()
            prepare(root, clock=lambda: now + RETRY_DELAY - 1, fetch=fetch,
                    persist=lambda *args: self.fail('early write'))
            self.assertEqual(requested, [])
            prepare(root, clock=lambda: now + RETRY_DELAY, fetch=fetch, persist=lambda *args: None)
            self.assertEqual(requested, [boc])
            self.assertEqual(load(root)['calendar:BoC']['attempt_count'], 2)
            prepare(root, clock=lambda: now + 2 * RETRY_DELAY, fetch=fetch,
                    persist=lambda *args: self.fail('third attempt'))
            self.assertEqual(requested, [boc])
