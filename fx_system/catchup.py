"""Pure eligibility check for the final verified M5 catch-up pass."""
from .provenance import key


def needs_m5_catchup(first_request, now, provenance, *, missing_recent=()):
    """Retry for a newly closed bar or a known gap in the current required window."""
    if type(first_request) is not int or type(now) is not int:
        return False
    expected_at_request=(first_request//300-1)*300
    expected_now=(now//300-1)*300
    return bool(missing_recent) or (expected_now>expected_at_request
            and provenance.get(key("m5",expected_now))!="Twelve Data")


def retry_window_open(now, deadline, wait, *, request_margin=20):
    """Leave room for quota wait and the bounded provider request."""
    return now + wait + request_margin < deadline
