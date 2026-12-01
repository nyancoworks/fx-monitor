"""A response received after a close does not prove a post-close snapshot."""
from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import Mock, patch

from fx_system.main import fetch


class ProviderClosedBoundaryTest(TestCase):
    def test_request_boundary_across_ny_sessions(self):
        for close_text in ('2026-03-06T22:00:00+00:00', '2026-03-08T22:00:00+00:00',
                           '2026-11-01T23:00:00+00:00', '2026-11-27T22:00:00+00:00'):
            close = int(datetime.fromisoformat(close_text).timestamp())
            for interval, step in (('5min', 300), ('1h', 3600)):
                start = datetime.fromtimestamp(close-step, timezone.utc)
                session = Mock()
                session._fx_minute_quota = None
                session.get.return_value.headers = {}
                session.get.return_value.status_code = 200
                session.get.return_value.json.return_value = {'values': [
                    {'datetime': start.strftime('%Y-%m-%d %H:%M:%S'),
                     'open': '1', 'high': '1.1', 'low': '0.9', 'close': '1.05'}
                ]}
                with self.subTest(close=close_text, interval=interval), patch('builtins.print'):
                    with patch('fx_system.main.time.time', side_effect=[close-1, close+1]):
                        rows, _ = fetch(session, 'synthetic-key', 'EUR/USD', interval, 1, close-1)
                    self.assertEqual(rows, [])
                    self.assertEqual(session._fx_response_received_at, close+1)
                    with patch('fx_system.main.time.time', side_effect=[close, close+1]):
                        rows, _ = fetch(session, 'synthetic-key', 'EUR/USD', interval, 1, close)
                    self.assertEqual(len(rows), 1)
