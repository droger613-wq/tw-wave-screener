# -*- coding: utf-8 -*-
"""三大法人買賣超籌碼資料：證交所 T86 (上市) ＋ 櫃買中心 dailyTrade (上櫃)。

提供 get_insti_metrics(target_date, codes)，回傳每檔股票的：
  - 今日買賣超（張）：外資 (f_1d)、投信 (t_1d)、自營商 (d_1d)、三大法人合計 (tot_1d)
  - 近 N 日累積買賣超（張）：外資 (f_5d)、投信 (t_5d)、三大法人合計 (tot_5d)
  - 連續買賣超天數：外資 (f_streak)、投信 (t_streak)、合計 (tot_streak)
  - 籌碼標籤：🏦土洋合買、🔥法人連買N日、🎯投信連買N日、⚠法人出貨

資料每日抓一次並快取到 data/insti_cache/YYYYMMDD.json（單位已換算為「張」）；
任何抓取失敗都只會回傳空結果，不得影響主程式的篩選流程。
"""
import os
import json
import time
import datetime
import requests
import urllib3

urllib3.disable_warnings()

CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'data', 'insti_cache')
NEED_DAYS = 5            # 近 5 個交易日，直接涵蓋今日與 5 日累積
MAX_LOOKBACK_DAYS = 16   # 往回找交易日的日曆天上限（含週末、連假）
SLEEP_SEC = 1.5          # 證交所／櫃買限流，請求間隔

HEADERS = {'User-Agent': 'Mozilla/5.0'}


def _num(s):
    try:
        return int(str(s).replace(',', '').strip())
    except (ValueError, TypeError):
        return 0


def _fetch_with_retry(fn, d, retries=2, wait_sec=2.0):
    last_err = None
    for attempt in range(retries):
        try:
            return fn(d)
        except Exception as e:
            last_err = e
            if attempt + 1 < retries:
                time.sleep(wait_sec)
    raise last_err


def _fetch_twse(d):
    r = requests.get('https://www.twse.com.tw/rwd/zh/fund/T86',
                     params={'date': d.strftime('%Y%m%d'), 'selectType': 'ALLBUT0999', 'response': 'json'},
                     headers=HEADERS, timeout=25, verify=False)
    r.raise_for_status()
    j = r.json()
    if j.get('stat') != 'OK' or not j.get('data'):
        return {}
    out = {}
    for row in j.get('data') or []:
        if len(row) < 19:
            continue
        code = str(row[0]).strip()
        if not code or code == '\u3000':
            continue
        f = round((_num(row[4]) + _num(row[7])) / 1000)
        t = round(_num(row[10]) / 1000)
        d_ = round(_num(row[11]) / 1000)
        total = round(_num(row[18]) / 1000)
        out[code] = dict(f=f, t=t, d=d_, total=total)
    return out


def _fetch_tpex(d):
    r = requests.get('https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade',
                     params={'type': 'Daily', 'sect': 'EW', 'date': d.strftime('%Y/%m/%d'), 'response': 'json'},
                     headers=HEADERS, timeout=25, verify=False)
    r.raise_for_status()
    j = r.json()
    tables = j.get('tables') or []
    if not tables:
        return {}
    rows = tables[0].get('data') or []
    if not rows:
        return {}
    out = {}
    for row in rows:
        if len(row) < 24:
            continue
        code = str(row[0]).strip()
        if not code or code == '\u3000':
            continue
        f = round(_num(row[10]) / 1000)
        t = round(_num(row[13]) / 1000)
        d_ = round(_num(row[22]) / 1000)
        total = round(_num(row[23]) / 1000)
        out[code] = dict(f=f, t=t, d=d_, total=total)
    return out


def _load_day(d, today):
    """回傳 dict(code → 當日法人買賣超張數)；空 dict 代表休市或尚未公布。"""
    path = os.path.join(CACHE_DIR, d.strftime('%Y%m%d') + '.json')
    if os.path.exists(path):
        try:
            with open(path, encoding='utf-8') as fh:
                return json.load(fh)
        except Exception:
            pass

    results = {}
    for fn in (_fetch_twse, _fetch_tpex):
        try:
            results[fn.__name__] = _fetch_with_retry(fn, d)
        except Exception as e:
            print(f"   ⚠️ 三大法人抓取失敗 {d} {fn.__name__}: {str(e)[:60]}")
            return {}   # 任一來源失敗就整日不快取，下次重抓
        time.sleep(SLEEP_SEC)

    twse_data = results['_fetch_twse']
    tpex_data = results['_fetch_tpex']
    data = {}
    data.update(twse_data)
    data.update(tpex_data)

    # 防止單邊缺資料寫入快取（一邊有資料、另一邊空代表某交易所尚未公布或異常）
    if bool(twse_data) != bool(tpex_data):
        return data

    # 兩邊皆有資料，或兩邊皆為空且 d < today（確認休市）才寫入快取
    if data or d < today:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump(data, fh, ensure_ascii=False)
    return data


def _calc_streak(days, code, key):
    """從最新一日往回計算連續買超(>0)或連續賣超(<0)天數。"""
    first = (days[0][1].get(code) or {}).get(key, 0)
    if first == 0:
        return 0
    sign = 1 if first > 0 else -1
    count = 0
    for _, day_data in days:
        val = (day_data.get(code) or {}).get(key, 0)
        if val * sign > 0:
            count += 1
        else:
            break
    return count * sign


def get_insti_metrics(target_date, codes):
    """target_date: datetime.date；codes: 股票代號（不含 .TW/.TWO）。
    回傳 (metrics, data_date, n_days)。失敗時 metrics 為空 dict。"""
    today = datetime.date.today()
    days = []   # [(date, data)] 新 → 舊
    d = target_date
    for _ in range(MAX_LOOKBACK_DAYS):
        if len(days) >= NEED_DAYS:
            break
        if d.weekday() < 5:
            data = _load_day(d, today)
            if data:
                days.append((d, data))
        d -= datetime.timedelta(days=1)
    if not days:
        return {}, None, 0

    metrics = {}
    latest_date, latest = days[0]
    span = len(days)
    for code in codes:
        if not any(code in day_data for _, day_data in days):
            continue
        t = latest.get(code) or {'f': 0, 't': 0, 'd': 0, 'total': 0}
        f_1d = t['f']
        t_1d = t['t']
        d_1d = t['d']
        tot_1d = t['total']

        f_5d = sum((day_data.get(code) or {}).get('f', 0) for _, day_data in days)
        t_5d = sum((day_data.get(code) or {}).get('t', 0) for _, day_data in days)
        tot_5d = sum((day_data.get(code) or {}).get('total', 0) for _, day_data in days)

        f_streak = _calc_streak(days, code, 'f')
        t_streak = _calc_streak(days, code, 't')
        tot_streak = _calc_streak(days, code, 'total')

        tags = []
        if f_1d > 0 and t_1d > 0 and tot_1d >= 100:
            tags.append('🏦土洋合買')
        if tot_streak >= 3 and tot_5d >= 200:
            tags.append(f'🔥法人連買{tot_streak}日')
        if t_streak >= 3 and t_5d >= 100:
            tags.append(f'🎯投信連買{t_streak}日')
        if tot_1d <= -300 and tot_5d <= -500:
            tags.append('⚠法人出貨')

        metrics[code] = dict(
            f_1d=f_1d, t_1d=t_1d, d_1d=d_1d, tot_1d=tot_1d,
            f_5d=f_5d, t_5d=t_5d, tot_5d=tot_5d,
            f_streak=f_streak, t_streak=t_streak, tot_streak=tot_streak,
            tags=tags, span=span,
        )
    return metrics, latest_date, span


def format_insti(m):
    """排行榜單行附註。無資料回傳『法人：無資料』。"""
    if not m:
        return '法人：無資料'
    s = (f"法人今日 外{m['f_1d']:+,}/投{m['t_1d']:+,}/自{m['d_1d']:+,}"
         f"｜5日 外{m['f_5d']:+,}/投{m['t_5d']:+,}/合{m['tot_5d']:+,}")
    if m['tags']:
        s += '｜' + ' '.join(m['tags'])
    return s
