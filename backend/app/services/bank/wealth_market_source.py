"""Bounded readers for the Eastmoney NAV and Xueqiu Sharpe used by AKShare."""
import asyncio
import hashlib
import json
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

import httpx

from ...domain.time import BEIJING, utc_iso, utc_now

BATCH_URL = 'https://fund.eastmoney.com/Data/Fund_JJJZ_Data.aspx'
BATCH_PARAMS = {'t': 1, 'lx': 1, 'letter': '', 'gsid': '', 'text': '', 'sort': 'zdf,desc',
                'page': '1,50000', 'dt': '1580914040623', 'onlySale': 0}
HISTORY_URL = 'https://fund.eastmoney.com/pingzhongdata/{}.js'
SHARPE_URL = 'https://danjuanfunds.com/djapi/fund/base/quote/data/index/analysis/{}'


async def download(client, url, *, limit, params=None, seconds=18):
    data = bytearray()
    async with asyncio.timeout(seconds):
        async with client.stream('GET', url, params=params, headers={'User-Agent': 'Mozilla/5.0'},
                                 timeout=httpx.Timeout(seconds, connect=5)) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes():
                data.extend(chunk)
                if len(data) > limit:
                    raise ValueError('SOURCE_RESPONSE_TOO_LARGE')
    return data, utc_now()


def read_field(text, pattern):
    match = re.search(pattern, text)
    if not match:
        raise ValueError('SOURCE_FIELD_MISSING')
    return json.JSONDecoder().raw_decode(text, match.end())[0]


def point(day, value, observed):
    nav = Decimal(str(value))
    if not nav.is_finite() or not Decimal('0.00000001') <= nav <= 1000000 or day > observed.astimezone(BEIJING).date():
        raise ValueError('INVALID_PUBLISHED_NAV')
    return {'date': day.isoformat(), 'nav': format(nav, '.8f'), 'available_at': utc_iso(observed)}


async def batch(client, codes):
    raw, observed = await download(client, BATCH_URL, limit=8_000_000, params=BATCH_PARAMS, seconds=40)
    text = raw.decode('utf-8-sig')
    days = [date.fromisoformat(d) for d in read_field(text, r'\bshowday["\x27]?\s*:\s*')]
    if len(days) != 2 or days[0] <= days[1] or days[0] > observed.astimezone(BEIJING).date():
        raise ValueError('BATCH_DATES_INVALID')
    results = {}
    for row in read_field(text, r'\bdatas["\x27]?\s*:\s*'):
        code = row[0]
        if code not in codes:
            continue
        if code in results:
            raise ValueError('BATCH_DUPLICATE_CODE')
        points = []
        for day, value in zip(days, (row[3], row[5])):
            if value in ('', '---', '--', None):
                continue
            try:
                points.append(point(day, value, observed))
            except (ValueError, InvalidOperation):
                continue
        results[code] = points[::-1]
    return results, observed, hashlib.sha256(raw).hexdigest()


async def history(client, code, start):
    raw, observed = await download(client, HISTORY_URL.format(code), limit=3_000_000)
    text = raw.decode('utf-8-sig')
    if read_field(text, r'\bvar\s+fS_code\s*=\s*') != code:
        raise ValueError('HISTORY_CODE_MISMATCH')
    points = {}
    for row in read_field(text, r'\bvar\s+Data_netWorthTrend\s*=\s*'):
        day = datetime.fromtimestamp(row['x'] / 1000, BEIJING).date()
        if day < start or row['y'] is None:
            continue
        if day in points:
            raise ValueError('HISTORY_DUPLICATE_DATE')
        points[day] = point(day, row['y'], observed)
    if len(points) < 2:
        raise ValueError('INSUFFICIENT_HISTORY')
    return [points[d] for d in sorted(points)], observed, hashlib.sha256(raw).hexdigest()


async def sharpe(client, code):
    raw, observed = await download(client, SHARPE_URL.format(code), limit=200_000)
    payload = json.loads(raw)
    if payload.get('result_code') != 0 or payload['data']['fund_code'] != code:
        raise ValueError('SHARPE_CODE_MISMATCH')
    rows = [row for row in payload['data']['index_data_list'] if row.get('range') == '1y']
    if len(rows) != 1:
        raise ValueError('MISSING_ONE_YEAR_SHARPE')
    value = Decimal(str(rows[0]['self_index']['sharpe_rank']))
    if not value.is_finite() or abs(value) > 1000:
        raise ValueError('INVALID_ONE_YEAR_SHARPE')
    return {'value': float(value), 'observed_at': utc_iso(observed)}, observed
