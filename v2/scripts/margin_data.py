# -*- coding: utf-8 -*-
"""融資融券籌碼資料：證交所 (上市) ＋ 櫃買中心 (上櫃)。

提供 get_margin_metrics(target_date, codes)，回傳每檔股票的：
  - 融資餘額 5 日增減率 (%)
  - 融資使用率 (%)            = 融資餘額 / 融資限額
  - 券資比 (%)                = 融券餘額 / 融資餘額
  - 融券 5 日增減率 (%)、當日回補／放空張數、回補跡象標籤

資料每日抓一次並快取到 data/margin_cache/YYYYMMDD.json；
任何抓取失敗都只會回傳空結果，不得影響主程式的篩選流程。
單位皆為「張」。
"""
import os
import json
import time
import datetime
import requests
import urllib3

urllib3.disable_warnings()

CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'data', 'margin_cache')
NEED_DAYS = 6          # 今日 + 前 5 個交易日 → 可算 5 日增減
MAX_LOOKBACK_DAYS = 16  # 往回找交易日的日曆天上限（含週末、連假）
COVER_DROP_PCT = 15.0   # 融券 5 日降幅達此值視為回補中
COVER_MIN_BASE = 100    # 融券 5 日前餘額低於此張數不判斷（基期太小，百分比失真）
HIGH_RATIO_PCT = 30.0   # 券資比達此值標示偏高
SLEEP_SEC = 1.5         # 證交所限流，請求間隔

HEADERS = {'User-Agent': 'Mozilla/5.0'}


def _num(s):
    try:
        return int(str(s).replace(',', '').strip())
    except (ValueError, TypeError):
        return 0


def _fetch_twse(d):
    r = requests.get('https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN',
                     params={'date': d.strftime('%Y%m%d'), 'selectType': 'STOCK', 'response': 'json'},
                     headers=HEADERS, timeout=25, verify=False)
    j = r.json()
    out = {}
    for t in j.get('tables') or []:
        fields = t.get('fields') or []
        if '代號' not in fields or len(fields) < 15:
            continue
        # 欄位名稱重複（買進/賣出/前日餘額 各出現兩次），用位置取值：
        # 2 資買 3 資賣 4 現償 5 前資 6 資餘額 7 資限額 / 8 券買(回補) 9 券賣(放空) 10 券償 11 前券 12 券餘額 13 券限額
        for row in t.get('data') or []:
            code = str(row[0]).strip()
            if not code or code == '\u3000':
                continue
            out[code] = dict(m_bal=_num(row[6]), m_limit=_num(row[7]),
                             s_bal=_num(row[12]), s_sell=_num(row[9]),
                             s_cover=_num(row[8]) + _num(row[10]))
    return out


def _fetch_tpex(d):
    r = requests.get('https://www.tpex.org.tw/www/zh-tw/margin/balance',
                     params={'date': d.strftime('%Y/%m/%d'), 'response': 'json'},
                     headers=HEADERS, timeout=25, verify=False)
    j = r.json()
    out = {}
    for t in j.get('tables') or []:
        f = t.get('fields') or []
        if '代號' not in f or '資餘額' not in f:
            continue
        ix = {name: f.index(name) for name in ('代號', '資餘額', '資限額', '券賣', '券買', '券償', '券餘額')}
        for row in t.get('data') or []:
            code = str(row[ix['代號']]).strip()
            if not code:
                continue
            out[code] = dict(m_bal=_num(row[ix['資餘額']]), m_limit=_num(row[ix['資限額']]),
                             s_bal=_num(row[ix['券餘額']]), s_sell=_num(row[ix['券賣']]),
                             s_cover=_num(row[ix['券買']]) + _num(row[ix['券償']]))
    return out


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


def _load_day(d, today):
    """回傳 dict(code → 當日餘額資料)；空 dict 代表休市或尚未公布。"""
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
            print(f"   ⚠️ 融資融券抓取失敗 {d} {fn.__name__}: {str(e)[:60]}")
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


def _pct(new, old, min_base=1):
    return (new - old) / old * 100 if old >= min_base else None


def get_margin_metrics(target_date, codes):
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
    oldest = days[-1][1]
    for code in codes:
        t = latest.get(code)
        if not t:
            continue
        base = oldest.get(code) if len(days) >= 2 else None
        m5 = _pct(t['m_bal'], base['m_bal']) if base else None
        s5 = _pct(t['s_bal'], base['s_bal'], COVER_MIN_BASE) if base else None
        use = t['m_bal'] / t['m_limit'] * 100 if t['m_limit'] > 0 else None
        ratio = t['s_bal'] / t['m_bal'] * 100 if t['m_bal'] > 0 else None
        tags = []
        if s5 is not None and s5 <= -COVER_DROP_PCT:
            tags.append('🔄回補中')
        elif t['s_cover'] >= COVER_MIN_BASE and t['s_cover'] > t['s_sell']:
            tags.append('↩今日回補>放空')
        if ratio is not None and ratio >= HIGH_RATIO_PCT and t['s_bal'] >= COVER_MIN_BASE:
            tags.append('⚠券資比高')
        metrics[code] = dict(m_bal=t['m_bal'], m5=m5, use=use, ratio=ratio, s_bal=t['s_bal'], s5=s5,
                             s_cover=t['s_cover'], s_sell=t['s_sell'], tags=tags,
                             span=len(days))
    return metrics, latest_date, len(days)


def _fmt(v, spec='+.1f', suffix='%'):
    return 'N/A' if v is None else format(v, spec) + suffix


def format_margin(m):
    """排行榜單行附註。無資料（如未開放融資融券的標的）回傳『無融資券資料』。"""
    if not m:
        return '融資券：無資料'
    s = (f"融資5日 {_fmt(m['m5'])}｜資使用率 {_fmt(m['use'], '.1f')}｜券資比 {_fmt(m['ratio'], '.1f')}"
         f"｜融券5日 {_fmt(m['s5'])}｜今日券 回補{m['s_cover']}/放空{m['s_sell']}")
    if m['tags']:
        s += '｜' + ' '.join(m['tags'])
    return s
