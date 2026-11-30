"""Parse public policy rates, official decisions and a partial release calendar."""
import csv
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from email.utils import parsedate_to_datetime
from html import unescape
import io
import re
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

AREAS = {
    'AU': ('AUD', 'RBA', 'Cash rate target'),
    'CA': ('CAD', 'BoC', 'Overnight rate target'),
    'CH': ('CHF', 'SNB', 'SNB policy rate'),
    'XM': ('EUR', 'ECB', 'Deposit facility rate'),
    'GB': ('GBP', 'BoE', 'Bank Rate'),
    'JP': ('JPY', 'BoJ', 'Overnight call rate guidance (around)'),
    'NZ': ('NZD', 'RBNZ', 'Official Cash Rate'),
    'US': ('USD', 'Fed', 'Federal funds target range midpoint'),
}
BIS = 'https://stats.bis.org/api/v1/data/WS_CBPOL/D.AU+CA+CH+XM+GB+JP+NZ+US?lastNObservations=14&format=csvfile'
POLICY = {
    'AUD': 'https://www.rba.gov.au/monetary-policy/int-rate-decisions/',
    'CAD': 'https://www.bankofcanada.ca/core-functions/monetary-policy/key-interest-rate/',
    'CHF': 'https://www.snb.ch/public/rss/en/mopo',
    'EUR': 'https://www.ecb.europa.eu/press/govcdec/mopo/{year}/html/index_include.en.html',
    'GBP': 'https://www.bankofengland.co.uk/rss/news',
    'JPY': 'https://www.boj.or.jp/en/rss/whatsnew.xml',
    'NZD': 'https://www.rbnz.govt.nz/monetary-policy/monetary-policy-decisions',
    'USD': 'https://www.federalreserve.gov/feeds/press_monetary.xml',
}
CALENDARS = {
    'BLS': ('USD', 'https://www.bls.gov/schedule/news_release/bls.ics'),
    'Fed': ('USD', 'https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm'),
    'BoC': ('CAD', 'https://www.bankofcanada.ca/content_type/upcoming-events/?feed=ical'),
    'ECB': ('EUR', 'https://www.ecb.europa.eu/press/calendars/mgcgc/html/index.en.html'),
    'RBA': ('AUD', 'https://www.rba.gov.au/schedules-events/board-meeting-schedules.html'),
    'BoE': ('GBP', 'https://www.bankofengland.co.uk/monetary-policy/upcoming-mpc-dates'),
    'BoJ': ('JPY', 'https://www.boj.or.jp/en/about/calendar/index.htm'),
    'SNB': ('CHF', 'https://www.snb.ch/en/services-events/digital-services/rss-calendar-feeds'),
    'RBNZ': ('NZD', 'https://www.rbnz.govt.nz/news-and-events/how-we-release-information'),
}
RSS_TITLES = {
    'CHF': r'\bMonetary policy assessment of\b',
    'GBP': r'Monetary Policy Summary and Minutes',
    'JPY': r'^Statement on Monetary Policy$',
    'USD': r'^Federal Reserve issues FOMC statement$',
}


def rates(raw, today):
    result = {}
    parsed = csv.DictReader(io.StringIO(raw.decode('utf-8-sig')))
    for row in parsed:
        area = row['REF_AREA']
        if area not in AREAS or (row['FREQ'], row['UNIT_MEASURE'], row['UNIT_MULT'],
                                 row['OBS_STATUS']) != ('D', '368', '0', 'A'):
            continue
        day, rate = date.fromisoformat(row['TIME_PERIOD']), row['OBS_VALUE']
        if day > today or not re.fullmatch(r'-?\d{1,3}(?:\.\d{1,8})?', rate):
            continue
        key = day.isoformat()
        series = result.setdefault(AREAS[area][0], {})
        if key in series and series[key] != rate:
            raise ValueError('ambiguous BIS observation')
        series[key] = rate
    if not result:
        raise ValueError('no BIS observations')
    return result


def _plain(value):
    return ' '.join(unescape(re.sub(r'<[^>]*>', ' ', value)).split())


def _rss(raw, currency):
    if re.search(rb'<!\s*(?:DOCTYPE|ENTITY)', raw, re.I):
        raise ValueError('unsupported XML declaration')
    for item in ElementTree.fromstring(raw).findall('.//item'):
        title = ' '.join((item.findtext('title') or '').split())
        if not re.search(RSS_TITLES[currency], title, re.I):
            continue
        stamp = item.findtext('pubDate')
        instant = (parsedate_to_datetime(stamp) if stamp else
                   datetime.fromisoformat(item.findtext('{http://purl.org/dc/elements/1.1/}date')))
        if instant.tzinfo is None:
            continue
        yield instant.date(), title, item.findtext('link') or ''


def _policy_rows(raw, currency, today):
    if currency in RSS_TITLES:
        yield from _rss(raw, currency)
        return
    html = raw.decode('utf-8')
    if currency == 'AUD':
        matches = re.findall(r'href="(/media-releases/(\d{4})/mr-[^"]+\.html)"[^>]*>\s*(\d{1,2} [A-Z][a-z]+) \2\s*</a>', html)
        for path, year, display in matches:
            day = datetime.strptime(f'{display} {year}', '%d %B %Y').date()
            yield day, 'Monetary policy decision', path
    elif currency == 'EUR':
        for stamp, path in re.findall(r'<dt isoDate="([\d-]+)"[^>]*>.*?</dt><dd><div class="title"><a href="([^"]+\.en\.html)"', html, re.S):
            if '/ecb.mp' in path:
                yield date.fromisoformat(stamp), 'Monetary policy decisions', path
    elif currency == 'CAD':
        for path, stamp in re.findall(r'href="([^"]*/fad-press-release-([\d-]+)/)"[^>]*>Interest rate announcement</a>', html):
            yield date.fromisoformat(stamp), 'Interest rate announcement', path
    elif currency == 'NZD':
        for row in re.findall(r'<tr\b[^>]*>(.*?)</tr>', html, re.S):
            stamp = re.match(r'\d{1,2} [A-Za-z]+ \d{4}\b', _plain(row))
            path = re.search(r'href="(/news-and-events/news/[^"]+)"[^>]*>Media release</a>', row)
            if stamp and path:
                day = datetime.strptime(stamp[0], '%d %B %Y').date()
                yield day, 'OCR decision', path[1]


def decision(raw, currency, url, today):
    candidates = [(day, title, path) for day, title, path in _policy_rows(raw, currency, today)
                  if today - timedelta(days=130) <= day <= today and path]
    if not candidates:
        raise ValueError('official decision missing')
    day, title, path = max(candidates)
    link = urlsplit(urljoin(url, path))
    if (link.scheme not in ('http', 'https') or link.netloc != urlsplit(url).netloc
            or not link.path.startswith('/') or not link.path.strip('/') or link.query or link.fragment):
        raise ValueError('invalid official publication reference')
    return {'date': day.isoformat(), 'title': title[:100], 'url': link._replace(scheme='https').geturl()}


def _ical(raw, currency):
    body = re.sub(r'\r?\n[ \t]', '', raw.decode('utf-8-sig')).replace('\r\n', '\n')
    if not body.startswith('BEGIN:VCALENDAR\n') or not body.rstrip().endswith('END:VCALENDAR'):
        raise ValueError('invalid calendar')
    for component in re.findall(r'^BEGIN:VEVENT\n(.*?)^END:VEVENT$', body, re.S | re.M):
        title = re.search(r'^SUMMARY:(.+)$', component, re.M)
        if not title or re.search(r'^STATUS:(?:CANCELLED|TENTATIVE)$', component, re.M):
            continue
        name = title[1].strip()
        if currency == 'USD' and name not in ('Consumer Price Index', 'Employment Situation', 'Producer Price Index',
                                              'Job Openings and Labor Turnover Survey', 'Employment Cost Index'):
            continue
        if currency == 'CAD' and name.lower() != 'interest rate announcement':
            continue
        if currency == 'CHF' and not (name.startswith('Monetary policy assessment of ') and 'press release' in name):
            continue
        start = re.search(r'^DTSTART(?:;TZID=([^:\n]+))?:(\d{8}T\d{6})(Z?)$', component, re.M)
        if not start:
            continue
        local = datetime.strptime(start[2], '%Y%m%dT%H%M%S')
        if start[3] and not start[1]:
            zone = 'UTC'
        elif start[1] == 'US-Eastern' and currency == 'USD' and not start[3]:
            zone = 'America/New_York'
        elif start[1] == 'Europe/Zurich' and currency == 'CHF' and not start[3]:
            zone = 'Europe/Zurich'
        else:
            continue
        yield local.date(), int(local.replace(tzinfo=ZoneInfo(zone)).timestamp()), zone, name


def _boj_calendar(html, today):
    table = html.split('Table : Release Schedule</caption>', 1)[1].split('</table>', 1)[0]
    month, year, current = None, today.year, None
    for row in re.findall(r'<tr>(.*?)</tr>', table, re.S):
        cells = [_plain(cell) for cell in re.findall(r'<td\b[^>]*>(.*?)</td>', row, re.S)]
        if len(cells) != 3:
            continue
        literal, hour, title = cells
        match = re.fullmatch(r'(?:(\w+)\.\s+)?(\d{1,2})', literal)
        if match:
            if match[1]:
                new_month = datetime.strptime(match[1][:3], '%b').month
                if month is None:
                    year = today.year + (1 if today.month - new_month > 6 else -1 if new_month - today.month > 6 else 0)
                elif new_month < month:
                    year += 1
                month = new_month
            if month:
                current = date(year, month, int(match[2]))
        if current and (title == 'Statement on Monetary Policy' or
                        title.startswith(('Tankan (', 'Corporate Goods Price Index (', 'Indicators for Core CPI'))):
            zone = 'Asia/Tokyo'
            stamp = None
            if re.fullmatch(r'\d{1,2}:\d\d', hour):
                time = datetime.strptime(hour, '%H:%M').time()
                stamp = int(datetime.combine(current, time, ZoneInfo(zone)).timestamp())
            yield current, stamp, zone, title


def calendar(raw, source, today, fetch=None):
    currency = CALENDARS[source][0]
    if source == 'ECB':
        html = raw.decode('utf-8')
        days = re.findall(r'<dt>\s*(\d\d/\d\d/\d{4})\s*</dt>\s*<dd>\s*'
                          r'Governing Council of the ECB: monetary policy meeting [^<]+\(Day 2\)', html)
        # The listing provides a date. Preserve it without deriving a release instant.
        events = [(datetime.strptime(day, '%d/%m/%Y').date(), None, None, 'ECB金融政策会合（2日目）')
                  for day in days]
    elif source == 'BoJ':
        events = list(_boj_calendar(raw.decode('utf-8'), today))
    elif source == 'SNB':
        html = raw.decode('utf-8')
        links = re.findall(r'href="(/public/ical/calendar/en/[0-9a-f-]+\.ics)"[^>]*>(?:(?!</a>).)*?'
                           r'>Calendar (\d{4})<', html, re.S)
        horizon = today + timedelta(days=21)
        years = {str(today.year), str(horizon.year)}
        selected = {year: path for path, year in links if year in years}
        if selected.keys() != years:
            raise ValueError('official SNB calendar link missing')
        events = [item for path in selected.values()
                  for item in _ical(fetch(urljoin(CALENDARS[source][1], path)), currency)]
    elif source == 'RBNZ':
        html = raw.decode('utf-8')
        match = re.search(r'href="(/news-and-events/how-we-release-information/ocr-decision-dates-[a-z0-9-]+)"'
                          r'[^>]*>Upcoming OCR announcements</a>', html)
        if not match:
            raise ValueError('official RBNZ calendar link missing')
        schedule = fetch(urljoin(CALENDARS[source][1], match[1])).decode('utf-8')
        table = schedule.split('Monetary policy and OCR dates', 1)[1].split('</table>', 1)[0]
        blocks = re.split(r'<strong>(\d{4})</strong>', table)
        events = []
        for year, block in zip(blocks[1::2], blocks[2::2]):
            for row in re.findall(r'<tr>(.*?)</tr>', block, re.S):
                cells = [_plain(cell) for cell in re.findall(r'<td>(.*?)</td>', row, re.S)]
                if len(cells) == 2 and cells[1].startswith(('Monetary Policy Statement', 'Monetary Policy Review')):
                    day = datetime.strptime(f'{cells[0]} {year}', '%d %B %Y').date()
                    events.append((day, None, 'Pacific/Auckland', cells[1]))
    elif source in ('Fed', 'RBA', 'BoE'):
        html = raw.decode('utf-8')
        if source == 'Fed':
            blocks = re.split(r'(\d{4}) FOMC Meetings\s*</', html)
            pattern = (r'fomc-meeting__month[^>]*><strong>([A-Z][a-z]+)</strong></div>\s*'
                       r'<div class="fomc-meeting__date[^>]*>\d{1,2}-(\d{1,2})\*?</div>')
            title = 'FOMC会合（最終日）'
        elif source == 'RBA':
            blocks = re.split(r'Board meeting schedule (\d{4})\s*</caption>', html)
            pattern = r'<th scope="row">([A-Z][a-z]+)</th>\s*<td>\d{1,2}&ndash;(\d{1,2}) \1</td>'
            title = 'RBA金融政策会合（最終日）'
        else:
            blocks = re.split(r'(\d{4}) confirmed dates</h2>', html)
            pattern = (r'<td>\s*\w+(?:\s|&nbsp;)+(\d{1,2})\s+([A-Z][a-z]+)'
                       r'(?:\s|&nbsp;)*</td>')
            title = 'BoE金融政策委員会の公表予定'
            blocks = [blocks[0], *(part.split('</table>', 1)[0] for part in blocks[1:])]
        events = [(datetime.strptime(f'{year} {month} {day}', '%Y %B %d').date(), None, None, title)
                  for year, block in zip(blocks[1::2], blocks[2::2])
                  for month, day in ([(b, a) for a, b in re.findall(pattern, block)]
                                     if source == 'BoE' else re.findall(pattern, block))]
    else:
        events = list(_ical(raw, currency))
    if not events or not any(day >= today - timedelta(days=31) for day, _, _, _ in events):
        raise ValueError('no recent official calendar evidence')
    return [{'date': day.isoformat(), 'scheduled_at_utc': stamp, 'timezone': zone, 'title': title}
            for day, stamp, zone, title in sorted(set(events), key=lambda e: (e[0], e[1] or 0, e[3]))
            if today - timedelta(days=1) <= day <= today + timedelta(days=21)]


def comparable_difference(base, quote, observations, today):
    # Compare only the same day's point overnight targets; no range midpoint,
    # guidance or different policy instrument is substituted.
    if not {base, quote} <= {'AUD', 'CAD', 'NZD'}:
        return None
    first, second = observations.get(base, {}), observations.get(quote, {})
    common = set(first) & set(second)
    if not common:
        return None
    day = max(common)
    if today - date.fromisoformat(day) > timedelta(days=10):
        return None
    return day, Decimal(first[day]) - Decimal(second[day])
