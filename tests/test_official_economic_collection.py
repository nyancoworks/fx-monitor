from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fx_system.murphy_report import _official_fundamentals
from fx_system import official_economic_sources as sources
from fx_system.official_economic_collection import prepare, load, for_pair, PATH


class OfficialEconomicTests(unittest.TestCase):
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
