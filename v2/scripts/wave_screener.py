# -*- coding: utf-8 -*-
"""【造浪多空轉折】全市場掃描。

版本沿革
--------
2026-09-15  資料正確性強化（本版）
    修正六項會「靜默產出錯誤資料」的問題：
    1. 代碼 API 全失敗時原本照樣跑完並寫出 universe_size=0 的存檔，能通過守門，
       使下一次執行整份失真。改為低於 MIN_UNIVERSE／MIN_POOL 即中止，不寫任何輸出。
    2. 停牌／當日無成交的股票，最後一根 K 棒是舊的，dropna() 攔不下來，會被當今日
       資料計分（250 檔樣本中 4 檔如此）。改為比對 K 棒日期，不符即排除並計數。
    3. 非交易日執行會產生標著週末、內容卻是前一交易日的存檔。改用探針
       （2330/2317/^TWII）取得真正的最後交易日，並以它為準覆寫資料日。
    4. ETF/ETN 可選排除（WAVE_INCLUDE_ETF=0），預設納入。
       實測影響很小：長度過濾早已擋掉 232 檔 5-6 碼 ETF，只有 8 檔 4 碼的進得來，
       實際通過價量門檻的僅 4 檔（0050/0052/0055/0056），新分數實跑報表中從未出現。
       註：舊版 0055 曾居多方榜首，成因是並列滿分的排序 bug，不是 ETF 本身。
       這 4 檔 ETF 的 yfinance 資料常落後一天，正好由第 2 項的過期攔截負責把關。
    5. 「方向」原本定義為「收盤 vs 20MA」，那是位階不是移動方向 —— 09-14 有 55 檔
       標「往上」卻下跌逾 1.5%（最極端 -14.05%）。改為「vs 前一日收盤」加 ±0.5%
       死區，三值往上／持平／下跌；位階另存 Stance 欄，仍由它驅動階段樹。
       報表同時印出實際漲跌幅，讓標籤無法蓋住資料。
    6. 個股例外與整批下載失敗原本靜默吞掉。改為分類計數並在掃描後列出。
    另：TPEx 改為先以正常憑證驗證取得，失敗才降級並明講；存檔超過
    SNAPSHOT_KEEP_DAYS 天自動清理。
    未處理：歷史 --date 仍使用今日的上市清單（存活者偏誤），需要歷史成分股資料才能解。
    備份：wave_screener_bak_20260915_hardening.py
    驗證：analysis/test_hardening.py

2026-09-15  Top10 昨日比對改讀前一次執行的存檔
    問題：昨日分數原本是同一次下載內用 iloc[-2] 現算的，於是
          (a) 昨日的篩選池被今日的價量門檻決定 —— 昨日在榜、今日停牌或量縮的股票
              會從報表上無聲消失，不會報「離開Top10」；
          (b) 隔了假日或跳過幾天沒跑時，比對的是「前一個交易日」而不是
              「上次真正報出去的榜單」，事件與使用者看到的前一份報表對不起來。
    修法：每次執行把榜單與全池狀態存成 data/YYYY-MM-DD_snapshot.json，
          下次執行讀回來當比對基準。附公式版本守門與 10 天過期守門，
          任一不符就退回舊行為並在報表標頭註明。另補「已離開篩選池」回報。
    注意：calc_levels() 用的 y 仍是「前一根 K 棒」，那是價位換算不是狀態比對，
          兩者不可混用。
    備份：wave_screener_bak_20260915_snapshot.py
    驗證：analysis/test_snapshot.py（11 項）

2026-09-15  分數公式改版
    問題：舊版 Long/Short 用「無界線性 → min(100,...)」，全市場約 12% 的股票並列
          滿分 100，sorted() 穩定排序使 Top10 實際由股票代號順序決定（09-14 當天
          79 檔並列 100，入榜的是代號最小的 10 檔，2454 聯發科等永遠排不進去）。
          活躍度同樣爆表：10 倍量會算成 +135。
    修法：每個分項改為有界且嚴格單調、中性一律 50 —— DMI 改用占比並以 ADX 加權，
          乖離率與量比改用 tanh 壓縮；三項權重和 = 1。另加確定性次要排序鍵。
    備份：wave_screener_bak_20260915_score.py
    驗證：analysis/compare_score_v2.py、analysis/compare_run_v2.py

2026-09-15  支撐壓力公式修正
    改為取「前一根」K 棒算古典樞紐點，支撐 = sorted([S1, S2, 20日最低]) 由高到低、
    壓力 = sorted([R1, R2, 20日最高]) 由低到高。11 檔抽驗 10 檔吻合到小數第 2 位。
    備份：wave_screener_old.py｜分析：analysis/造浪報表反推結論.md
"""
import yfinance as yf
import pandas as pd
import datetime
import warnings
import requests
import sys
import numpy as np
import math
import time
import os
import json
import glob
import collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from margin_data import get_margin_metrics, format_margin
from insti_data import get_insti_metrics, format_insti

sys.stdout.reconfigure(encoding='utf-8')
warnings.filterwarnings("ignore")

# 篩選設定：
MIN_PRICE = float(os.getenv("WAVE_MIN_PRICE", "4.0"))
MIN_TURNOVER = float(os.getenv("WAVE_MIN_TURNOVER", "30000000.0"))  # 30M TWD 20-day average turnover
MIN_VOLUME = int(os.getenv("WAVE_MIN_VOLUME", "0"))  # Disabled by default in favor of turnover
LIQ_WINDOW = 20
TOP10_MIN_SCORE = os.getenv("WAVE_TOP10_MIN_SCORE", "")
TOP10_MIN_SCORE = float(TOP10_MIN_SCORE) if TOP10_MIN_SCORE else None
TOP10_SIZE = 10

# 階段閥值設定：
BULL_ACCEL_RSI = 80.0
BEAR_ACCEL_RSI = 25.0
BREAKOUT_VOL_RATIO = 1.5
BREAKOUT_MIN_PCT = 1.0
BREAKOUT_SLOPE_DAYS = 5
BREAKOUT_MIN_SLOPE = -1.0
BREAKOUT_REQUIRE_RED = True      # 多3 防假突破：需收紅K (Close >= Open)
BREAKOUT_MIN_CLOSE_POS = 0.5     # 多3 防假突破：收盤位於當日振幅上半部 (≥ 50%)


# 分數公式參數（設計說明見 analyze_wave_phase 內註解）
W_RSI = 0.35              # RSI 動能權重
W_DMI = 0.35              # DMI 方向權重
W_TREND = 0.30            # 5MA/20MA 乖離權重
ADX_FULL_TREND = 25.0     # ADX 達此值時，方向分數給滿信心
TREND_SCALE = 6.0         # 乖離率(%) 壓縮尺度：±6% → 約 ±38 分
VOL_SCALE = 0.8           # 量比取對數後的壓縮尺度
MOVE_SCALE = 5.0          # 漲跌幅(%) 壓縮尺度

# Top10 昨日比對：讀前一次執行存下的 *_snapshot.json，而非同一次下載的前一根 K 棒
SCORE_FORMULA_VERSION = "score_v3_20261123_v2"   # 公式或階段規則改版時必須更動，避免跨版本比對失真
SNAPSHOT_MAX_AGE_DAYS = 10                    # 存檔超過這麼多天視為過期
SNAPSHOT_KEEP_DAYS = int(os.getenv("WAVE_SNAPSHOT_KEEP_DAYS", "120"))  # 超過則自動清理

# 健全性門檻：低於此值視為抓取／掃描失敗，直接中止，不寫出 CSV 與存檔。
# 靜默產出空報表比報錯更危險 —— 空存檔會讓下一次比對整份失真。
MIN_UNIVERSE = int(os.getenv("WAVE_MIN_UNIVERSE", "500"))   # 代碼清單最低檔數
MIN_POOL = int(os.getenv("WAVE_MIN_POOL", "100"))           # 運算池最低檔數

# ETF/ETN 預設納入。長度過濾本來就只留 4 碼，5-6 碼的 232 檔 ETF 進不來，
# 實際會進池的只有 0050/0051/0052/0053/0055/0056/0057/0061 這 8 檔。
# 設 WAVE_INCLUDE_ETF=0 可排除。
INCLUDE_ETF = os.getenv("WAVE_INCLUDE_ETF", "1").lower() not in ("0", "false", "no", "")
DIR_DEADBAND = float(os.getenv("WAVE_DIR_DEADBAND", "0.5"))  # 方向死區(%)，見 analyze_wave_phase

def _is_etf(code):
    """00 開頭的 4 碼代碼是 ETF／ETN（0050、0056…），不是個股。"""
    return code.startswith("00")


def get_all_tw_tickers():
    tickers = {}
    skipped_etf = 0
    failures = []
    print("正在從證交所與櫃買中心下載全台股代碼與名稱清單...")

    try:
        twse_url = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
        res = requests.get(twse_url, timeout=10)
        res.raise_for_status()
        for item in res.json():
            code = item.get("Code")
            name = item.get("Name")
            if code and len(code) == 4 and code.isdigit():
                if _is_etf(code) and not INCLUDE_ETF:
                    skipped_etf += 1
                    continue
                tickers[f"{code}.TW"] = f"{code} {name}"
    except Exception as e:
        failures.append(f"證交所：{e}")

    tpex_url = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes"
    try:
        # 先以正常憑證驗證取得；TPEx 憑證鏈偶有問題時才降級，且必須明講。
        res = requests.get(tpex_url, timeout=10)
        res.raise_for_status()
    except Exception as e_verified:
        print(f"⚠️  櫃買中心 TLS 驗證失敗（{e_verified}），改以不驗證憑證重試")
        try:
            res = requests.get(tpex_url, timeout=10, verify=False)
            res.raise_for_status()
        except Exception as e:
            failures.append(f"櫃買中心：{e}")
            res = None
    if res is not None:
        try:
            for item in res.json():
                code = item.get("SecuritiesCompanyCode")
                name = item.get("CompanyName")
                if code and len(code) == 4 and code.isdigit():
                    if _is_etf(code) and not INCLUDE_ETF:
                        skipped_etf += 1
                        continue
                    tickers[f"{code}.TWO"] = f"{code} {name}"
        except Exception as e:
            failures.append(f"櫃買中心解析：{e}")

    for f in failures:
        print(f"⚠️  代碼清單抓取失敗 —— {f}")
    if skipped_etf:
        print(f"   已排除 {skipped_etf} 檔 ETF/ETN（設 WAVE_INCLUDE_ETF=1 可納入）")

    if len(tickers) < MIN_UNIVERSE:
        raise SystemExit(
            f"❌ 只取得 {len(tickers)} 檔代碼，低於下限 {MIN_UNIVERSE}，判定為抓取失敗。\n"
            f"   已中止，不會寫出報表或存檔（避免空存檔污染下次比對）。"
            + ("".join(f"\n   原因：{f}" for f in failures) if failures else ""))

    print(f"✅ 成功下載 {len(tickers)} 檔台股代碼！")
    return tickers

def calc_levels(h, l, c, low20, high20):
    # 以當日收盤 K 棒的 H/L/C 推算明日樞紐點支撐壓力
    p = (h + l + c) / 3
    s1 = p * 2 - h
    r1 = p * 2 - l
    s2 = p - (h - l)
    r2 = p + (h - l)
    supports = sorted([s1, s2, low20], reverse=True)
    resistances = sorted([r1, r2, high20])
    return tuple(round(x, 2) for x in supports), tuple(round(x, 2) for x in resistances)

# 階段標籤。多6／空6 原名「噴出高潮／殺跌高潮」，但回測顯示其後多為「延續」而非反轉，
# 「高潮」會被讀成見頂訊號，故改名（2026-10-05）。
L_BULL6 = "多6 加速噴出－往上"
L_BULL4 = "多4 主升浪－往上"
L_BULL3 = "多3 突破造浪－往上"
L_BULL1 = "多1 整理－往上"
L_BULL0 = "多0 無多方浪"
L_BEAR6 = "空6 加速殺跌－下跌"
L_BEAR4 = "空4 主跌浪－下跌"
L_BEAR3 = "空3 跌破造浪－下跌"
L_BEAR1 = "空1 整理－下跌"
L_BEAR0 = "空0 無空方浪"


def default_params():
    """目前生效的階段參數。回測可傳入覆寫版本比較不同設定；值為 None 代表停用該條件。"""
    return dict(
        bull_accel_rsi=BULL_ACCEL_RSI,
        bear_accel_rsi=BEAR_ACCEL_RSI,
        breakout_vol_ratio=BREAKOUT_VOL_RATIO,
        breakout_min_pct=BREAKOUT_MIN_PCT,
        breakout_slope_days=BREAKOUT_SLOPE_DAYS,
        breakout_min_slope=BREAKOUT_MIN_SLOPE,
        breakout_require_red=BREAKOUT_REQUIRE_RED,
        breakout_min_close_pos=BREAKOUT_MIN_CLOSE_POS,
    )


def legacy_params():
    """2026-10-05 以前的階段規則（多3 無量能／幅度／斜率條件）。供對照與等價測試用。"""
    return dict(bull_accel_rsi=75.0, bear_accel_rsi=30.0, breakout_vol_ratio=None,
                breakout_min_pct=None, breakout_slope_days=5, breakout_min_slope=None,
                breakout_require_red=False, breakout_min_close_pos=None)


def _py_clip(x):
    """與舊版 min(100, max(0, x)) 逐值一致：NaN 會變 0（Python 的 max(0, nan) 回傳 0）。"""
    x = np.asarray(x, dtype=float)
    return np.where(np.isnan(x), 0.0, np.clip(x, 0.0, 100.0))


def passes_liquidity(close, volume, turnover20):
    """篩選池門檻。可吃純量或陣列（回測用陣列），回傳布林。

    2026-10-05 起改以「20 日平均成交金額」為主：舊版「當日成交 ≥ 500 張」
    (1) 與股價無關 —— 500 張的 5000 元股是 25 億，5 元股只有 250 萬；
    (2) 只看單日 —— 量縮一天就掉出池子，空方 Top10 有 17% 隔日因此消失、隔幾天又回來。
    MIN_VOLUME 預設 0（停用），設環境變數 WAVE_MIN_VOLUME 可恢復單日張數條件。"""
    ok = np.asarray(close, dtype=float) > MIN_PRICE
    if MIN_VOLUME:
        ok = ok & (np.asarray(volume, dtype=float) >= MIN_VOLUME)
    if MIN_TURNOVER:
        ok = ok & (np.asarray(turnover20, dtype=float) >= MIN_TURNOVER)
    return ok


def compute_frame(df, p=None):
    """整條時間序列一次算完所有指標、分數與階段（向量化）。

    每日掃描只取最後兩根（analyze_wave_phase），回測則使用全部歷史 ——
    兩者共用這一份邏輯，避免「回測驗的」與「每天跑的」是兩套不同的規則。"""
    p = p or default_params()
    df = df.copy()
    c, h, l, v = df['Close'], df['High'], df['Low'], df['Volume']
    prev_c = c.shift(1)

    df['5MA'] = c.rolling(window=5).mean()
    df['10MA'] = c.rolling(window=10).mean()
    df['20MA'] = c.rolling(window=20).mean()
    std = c.rolling(window=20).std()
    df['UpperBB'] = df['20MA'] + 2 * std
    df['LowerBB'] = df['20MA'] - 2 * std

    delta = c.diff()
    ema_up = delta.clip(lower=0).ewm(com=13, adjust=False).mean()
    ema_down = (-1 * delta.clip(upper=0)).ewm(com=13, adjust=False).mean()
    df['RSI'] = 100 - (100 / (1 + ema_up / ema_down))

    # 獨立雙向動能 DMI (+DI, -DI) 計算
    high_diff = h.diff()
    low_diff = -1 * l.diff()
    plus_dm = pd.Series(np.where((high_diff > low_diff) & (high_diff > 0), high_diff, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((low_diff > high_diff) & (low_diff > 0), low_diff, 0.0), index=df.index)
    tr = pd.concat([h - l, (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1/14, adjust=False).mean()
    df['+DI'] = 100 * plus_dm.ewm(alpha=1/14, adjust=False).mean() / atr
    df['-DI'] = 100 * minus_dm.ewm(alpha=1/14, adjust=False).mean() / atr

    # ADX：趨勢強度。用來調節方向分數的信心 —— 盤整無趨勢時讓分數收斂回中性 50
    di_sum_s = (df['+DI'] + df['-DI']).replace(0, np.nan)
    dx = 100 * (df['+DI'] - df['-DI']).abs() / di_sum_s
    df['ADX'] = dx.fillna(0).ewm(alpha=1/14, adjust=False).mean()

    df['Vol20'] = v.rolling(window=20).mean()
    df['Low20'] = l.rolling(window=20).min()
    df['High20'] = h.rolling(window=20).max()
    df['Turnover20'] = (c * v).rolling(window=LIQ_WINDOW).mean()

    # 分數設計原則：每個分項都有界、且嚴格單調，中性一律 = 50。
    # 舊版用「無界線性 → min(100,...)」，結果 12% 的股票並列滿分 100，
    # Top10 實際上變成由股票代號順序決定 —— 正好砍掉篩選器唯一在乎的頂端排序。
    ma20 = df['20MA']
    trend_bias = np.where(ma20 > 0, (df['5MA'] - ma20) / ma20 * 100, 0.0)

    # (1) 動能：RSI 本身即 0~100、中性 50
    rsi_dev = df['RSI'] - 50

    # (2) 方向：DMI 改用「占比」而非絕對值，天生有界；再用 ADX 當信心權重
    di_sum = df['+DI'] + df['-DI']
    di_bal = np.where(di_sum > 0, 100 * df['+DI'] / di_sum, 50.0)
    adx = df['ADX'].fillna(0.0)
    di_dev = (di_bal - 50) * np.minimum(1.0, adx / ADX_FULL_TREND)

    # (3) 趨勢乖離：tanh 壓縮，永不飽和，頂端排序恆可分辨
    trend_dev = 50 * np.tanh(trend_bias / TREND_SCALE)

    # 權重和 = 1 → 數學上限才會是 100，實務落在 15~90，clip 僅作保險
    edge = W_RSI * rsi_dev + W_DMI * di_dev + W_TREND * trend_dev
    df['Long'] = _py_clip(50 + edge)
    df['Short'] = _py_clip(50 - edge)

    # 活躍度：量比先取對數再壓縮（舊版 10 倍量會算成 +135，直接爆表）
    vol_ratio = np.where(df['Vol20'] > 0, v / df['Vol20'], 1.0)
    df['VolRatio'] = vol_ratio
    pct_abs = (c - prev_c).abs() / prev_c * 100
    vol_term = 50 * np.tanh(np.log(np.maximum(vol_ratio, 0.01)) / VOL_SCALE)
    move_term = 50 * np.tanh(pct_abs / MOVE_SCALE)
    df['Active'] = _py_clip(50 + 0.5 * vol_term + 0.5 * move_term)

    # 位階：收盤相對 20MA。這是「站在均線的哪一邊」，驅動整棵波浪階段樹，
    # 不是價格的移動方向 —— 兩者過去被混為一談，導致大跌的股票被標成「往上」。
    is_bull = (c > ma20).to_numpy()
    df['Stance'] = np.where(is_bull, '站上均線', '跌破均線')

    # 方向：當日相對前一日收盤的實際移動，加 ±DIR_DEADBAND% 死區避免零附近翻面。
    # 死區 0.5% 落在單日漲跌幅 p25(0.66%) 下方，約兩成個股會判為「持平」。
    signed = np.where(prev_c > 0, (c - prev_c) / prev_c * 100, 0.0)
    df['SignedChg'] = signed
    df['Direction'] = np.select([signed > DIR_DEADBAND, signed < -DIR_DEADBAND], ['往上', '下跌'], '持平')

    # 多3「突破造浪」：舊版只要求「昨收 ≤ 20MA、今收 > 20MA」，回測無優勢且約兩成隔日跌回。
    # 2026-10-05 起須同時滿足：量比、站上幅度、20MA 不明顯下彎（參數見檔頭）。
    # 2026-11-23 起新增防假突破：收紅K (Close >= Open) 且收盤位於當日振幅上半部 (≥ 50%)。
    prev_ma20 = ma20.shift(1)
    above_pct = ((c / ma20 - 1) * 100).to_numpy()
    slope = ((ma20 / ma20.shift(p['breakout_slope_days']) - 1) * 100).to_numpy()
    o = df['Open'] if 'Open' in df.columns else prev_c
    is_red = (c >= o).to_numpy()
    rng = h - l
    close_pos = np.where(rng > 0, (c - l) / rng, 1.0)
    df['AbovePct'] = above_pct
    df['MA20Slope'] = slope
    df['IsRed'] = is_red
    df['ClosePos'] = close_pos
    cross_up = ((prev_c <= prev_ma20) & (c > ma20)).to_numpy()
    cross_dn = ((prev_c >= prev_ma20) & (c < ma20)).to_numpy()
    df['CrossUp'] = cross_up
    breakout = cross_up.copy()
    if p['breakout_vol_ratio'] is not None:
        breakout &= vol_ratio >= p['breakout_vol_ratio']
    if p['breakout_min_pct'] is not None:
        breakout &= above_pct >= p['breakout_min_pct']
    if p['breakout_min_slope'] is not None:
        breakout &= slope >= p['breakout_min_slope']
    if p.get('breakout_require_red'):
        breakout &= is_red
    if p.get('breakout_min_close_pos') is not None:
        breakout &= close_pos >= p['breakout_min_close_pos']

    rsi = df['RSI'].to_numpy()
    ma5, ma10, ma20n = df['5MA'].to_numpy(), df['10MA'].to_numpy(), ma20.to_numpy()
    cn = c.to_numpy()
    bull_accel = is_bull & (cn > df['UpperBB'].to_numpy()) & (rsi >= p['bull_accel_rsi'])
    bull_main = is_bull & (ma5 > ma10) & (ma10 > ma20n)
    bear_accel = ~is_bull & (cn < df['LowerBB'].to_numpy()) & (rsi <= p['bear_accel_rsi'])
    bear_main = ~is_bull & (ma5 < ma10) & (ma10 < ma20n)
    phase = np.select(
        [bull_accel, bull_main, is_bull & breakout, is_bull,
         bear_accel, bear_main, ~is_bull & cross_dn],
        [L_BULL6, L_BULL4, L_BULL3, L_BULL1, L_BEAR6, L_BEAR4, L_BEAR3],
        default=L_BEAR1)
    df['BullPhase'] = np.where(is_bull, phase, L_BULL0)
    df['BearPhase'] = np.where(is_bull, L_BEAR0, phase)
    df['Bias'] = np.where(df['Long'] > df['Short'], '多方', '空方')
    return df


def analyze_wave_phase(df, p=None):
    """回傳 (前一根, 最後一根) 兩個 dict，欄位與舊版相同，另加 VolRatio／Turnover20 等。"""
    f = compute_frame(df, p)
    results = []
    for i in (-2, -1):
        r = f.iloc[i]
        results.append({
            'Close': float(r['Close']),
            'High': float(r['High']),
            'Low': float(r['Low']),
            'Low20': float(r['Low20']),
            'High20': float(r['High20']),
            'Long': float(r['Long']),
            'Short': float(r['Short']),
            'Active': float(r['Active']),
            'BullPhase': str(r['BullPhase']),
            'BearPhase': str(r['BearPhase']),
            'Direction': str(r['Direction']),   # 當日實際移動（往上／持平／下跌）
            'Stance': str(r['Stance']),         # 相對 20MA 的位階（站上／跌破均線）
            'PctChange': round(float(r['SignedChg']), 2),
            'Bias': str(r['Bias']),
            'VolRatio': float(r['VolRatio']),
            'Turnover20': float(r['Turnover20']),
            'AbovePct': float(r['AbovePct']),
            'MA20Slope': float(r['MA20Slope']),
            'ClosePos': float(r['ClosePos']),
            'IsRed': bool(r['IsRed']),
        })
    return results[0], results[1]


def probe_last_trading_day(start_date, end_date):
    """用流動性最高的標的當探針，回傳 end_date 之前實際有成交量 K 棒的最後一個交易日。
    週末／假日／休市日執行時 target_dt 本身沒有成交量，不能直接拿來當資料日。"""
    for probe in ("2330.TW", "2317.TW"):
        try:
            df = yf.download(probe, start=start_date, end=end_date,
                             progress=False, threads=False)
            if len(df):
                if isinstance(df.columns, pd.MultiIndex):
                    c = df['Close'][probe]
                    v = df['Volume'][probe]
                else:
                    c = df['Close']
                    v = df['Volume']
                valid = df[(c.notna()) & (v > 0)]
                if len(valid):
                    return valid.index[-1].date()
        except Exception:
            continue
    return None


def prune_snapshots(save_dir, keep_days):
    """清掉過舊的存檔，避免無限累積（每份約 150 KB，一年交易日約 35 MB）。"""
    if keep_days <= 0:
        return 0
    cutoff = (datetime.date.today() - datetime.timedelta(days=keep_days)).strftime("%Y-%m-%d")
    removed = 0
    for f in glob.glob(os.path.join(save_dir, "*_snapshot.json")):
        d = os.path.basename(f)[:10]
        try:
            datetime.datetime.strptime(d, "%Y-%m-%d")
        except ValueError:
            continue
        if d < cutoff:
            try:
                os.remove(f)
                removed += 1
            except OSError:
                pass
    return removed


def load_prev_snapshot(save_dir, display_date):
    """取 display_date 之前最近一次的執行存檔，回傳 (snapshot, 說明)。
    找不到／版本不符／過期時回傳 (None, 原因)，呼叫端會退回前一根 K 棒比對。"""
    dated = []
    for f in glob.glob(os.path.join(save_dir, "*_snapshot.json")):
        d = os.path.basename(f)[:10]
        try:
            datetime.datetime.strptime(d, "%Y-%m-%d")
        except ValueError:
            continue
        if d < display_date:
            dated.append((d, f))
    if not dated:
        return None, "找不到前次執行存檔"

    d, path = max(dated)
    try:
        with open(path, encoding="utf-8") as fh:
            snap = json.load(fh)
    except Exception as e:
        return None, f"存檔 {d} 讀取失敗（{e}）"

    if snap.get("formula_version") != SCORE_FORMULA_VERSION:
        return None, (f"存檔 {d} 的公式版本 {snap.get('formula_version')} "
                      f"與目前 {SCORE_FORMULA_VERSION} 不同，跨版本比對會失真")

    gap = (datetime.datetime.strptime(display_date, "%Y-%m-%d").date()
           - datetime.datetime.strptime(d, "%Y-%m-%d").date()).days
    if gap > SNAPSHOT_MAX_AGE_DAYS:
        return None, f"最近存檔為 {d}，相隔 {gap} 天已過期（上限 {SNAPSHOT_MAX_AGE_DAYS} 天）"
    return snap, f"前次執行存檔 {d}（相隔 {gap} 天）"


def save_snapshot(save_dir, display_date, data_dict, ticker_dict, t_bull, t_bear):
    """存下本次執行的完整狀態，供下次執行做 Top10 與階段比對。"""
    snap = {
        "date": display_date,
        "formula_version": SCORE_FORMULA_VERSION,
        "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "universe_size": len(data_dict),
        "bull_top10": list(t_bull),
        "bear_top10": list(t_bear),
        "stocks": {},
    }
    for tk, d in data_dict.items():
        t = d["today"]
        snap["stocks"][tk] = {
            "name": ticker_dict.get(tk, tk.split(".")[0]),
            "Long": round(float(t["Long"]), 2),
            "Short": round(float(t["Short"]), 2),
            "Active": round(float(t["Active"]), 2),
            "Bias": t["Bias"],
            "Direction": t["Direction"],
            "Stance": t["Stance"],
            "PctChange": t["PctChange"],
            "BullPhase": t["BullPhase"],
            "BearPhase": t["BearPhase"],
            "Close": round(float(t["Close"]), 2),
        }
    path = os.path.join(save_dir, f"{display_date}_snapshot.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(snap, fh, ensure_ascii=False, indent=1)
    return path


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", type=str, default=None, help="Target date YYYY-MM-DD")
    args, _ = parser.parse_known_args()

    ticker_dict = get_all_tw_tickers()
    tickers = list(ticker_dict.keys())
    
    if args.date:
        target_dt = datetime.datetime.strptime(args.date, "%Y-%m-%d").date()
        end_date = target_dt + datetime.timedelta(days=1)
        display_date = target_dt.strftime("%Y-%m-%d")
    else:
        # 自動判斷時間：下午 3:30 (15:30) 以後，yfinance 通常已更新當日資料，使用今日；否則使用昨日
        now = datetime.datetime.now()
        if now.time() >= datetime.time(15, 30):
            target_dt = datetime.date.today()
        else:
            target_dt = datetime.date.today() - datetime.timedelta(days=1)
            
        end_date = target_dt + datetime.timedelta(days=1)
        display_date = target_dt.strftime("%Y-%m-%d")
        
    start_date = end_date - datetime.timedelta(days=120)

    # 校正資料日：報表與存檔都必須標上「真正有 K 棒的那一天」。
    # 否則週末執行會產生標著週日、內容卻是週五的存檔；連跑兩天就會拿
    # 兩份相同資料互比，事件全空卻看起來像「今天很平靜」。
    actual_dt = probe_last_trading_day(start_date, end_date)
    if actual_dt is None:
        raise SystemExit("❌ 探針取不到任何行情資料，已中止（不寫出報表或存檔）。")
    if actual_dt != target_dt:
        print(f"⚠️  {target_dt} 無行情資料（非交易日或尚未更新），"
              f"改用實際最後交易日 {actual_dt}")
        target_dt = actual_dt
        end_date = target_dt + datetime.timedelta(days=1)
        start_date = end_date - datetime.timedelta(days=120)
        display_date = actual_dt.strftime("%Y-%m-%d")

    print(f"\n開始執行【造浪多空轉折】自動掃描 (資料日: {display_date})")
    print(f"預計花費 10~15 分鐘，請耐心等候...\n")
    
    data_dict = {}
    stats = collections.Counter()
    failed_batches = []

    batch_size = 50
    for i in range(0, len(tickers), batch_size):
        batch = tickers[i:i+batch_size]
        print(f"正在分析第 {i+1} ~ {min(i+batch_size, len(tickers))} 檔...")
        try:
            df = yf.download(batch, start=start_date, end=end_date, progress=False, threads=False)
        except Exception as e:
            stats['整批下載失敗'] += len(batch)
            failed_batches.append((i, str(e)[:80]))
            time.sleep(5)
            continue
            
        for ticker in batch:
            try:
                if isinstance(df.columns, pd.MultiIndex):
                    if ticker not in df['Close'].columns:
                        continue
                    df_calc = pd.DataFrame({
                        'Open': df['Open'][ticker], 'Close': df['Close'][ticker],
                        'High': df['High'][ticker], 'Low': df['Low'][ticker],
                        'Volume': df['Volume'][ticker]
                    }).dropna()
                else:
                    df_calc = pd.DataFrame({
                        'Open': df['Open'], 'Close': df['Close'],
                        'High': df['High'], 'Low': df['Low'],
                        'Volume': df['Volume']
                    }).dropna()
                    
                if len(df_calc) < 30:
                    stats['資料太短'] += 1
                    continue

                # 停牌／當日無成交者，最後一根 K 棒是「最後有成交的那天」。
                # dropna() 攔不下它 —— 不檢查就會拿舊價當今日資料計分。
                if df_calc.index[-1].date() != target_dt:
                    stats['資料過期'] += 1
                    continue

                vol_shares = df_calc['Volume'].iloc[-1]
                close_price = df_calc['Close'].iloc[-1]
                turnover20 = (df_calc['Close'] * df_calc['Volume']).tail(20).mean()
                if not passes_liquidity(close_price, vol_shares, turnover20):
                    stats['價量未達'] += 1
                    continue
                    
                yesterday, today = analyze_wave_phase(df_calc)
                
                data_dict[ticker] = {
                    'yesterday': yesterday,
                    'today': today
                }
            except Exception:
                stats['計算例外'] += 1

    print()
    print(f"掃描統計：納入運算池 {len(data_dict)} 檔")
    for k in ('資料過期', '價量未達', '資料太短', '計算例外', '整批下載失敗'):
        if stats.get(k):
            print(f"   排除 {k} {stats[k]} 檔")
    if failed_batches:
        print(f"   ⚠️  有 {len(failed_batches)} 批下載失敗（共 {stats['整批下載失敗']} 檔），本次結果不完整")
        for idx, err in failed_batches[:3]:
            print(f"      第 {idx+1} 批起：{err}")

    # 靜默產出空報表比報錯更危險 —— 空存檔會讓下一次比對整份失真。
    if len(data_dict) < MIN_POOL:
        raise SystemExit(
            f"❌ 運算池只有 {len(data_dict)} 檔，低於下限 {MIN_POOL}，判定為掃描失敗。" + chr(10) +
            "   已中止，不會寫出報表或存檔。")

    print("\n資料分析完成，正在計算 Top 10 與轉折狀態...\n")
    
    valid_tickers = list(data_dict.keys())
    
    def top10_by_score(day, field):
        candidates = valid_tickers
        if TOP10_MIN_SCORE is not None:
            candidates = [x for x in candidates if data_dict[x][day][field] >= TOP10_MIN_SCORE]
        # 次要鍵：活躍度(降冪) → 代號(升冪)。同分時排序確定，不再由 dict 插入順序決定
        return sorted(candidates,
                      key=lambda x: (-data_dict[x][day][field],
                                     -data_dict[x][day]['Active'],
                                     x))[:TOP10_SIZE]

    t_bull = top10_by_score('today', 'Long')
    t_bear = top10_by_score('today', 'Short')

    # 昨日基準：優先讀前一次執行的存檔（＝上次真正報出去的榜單與狀態）；
    # 讀不到才退回同一次下載的前一根 K 棒，並在報表上註明是哪一種。
    save_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'data')
    os.makedirs(save_dir, exist_ok=True)
    snap, snap_note = load_prev_snapshot(save_dir, display_date)
    if snap:
        y_bull = snap['bull_top10']
        y_bear = snap['bear_top10']
        prev_state = snap['stocks']
        basis_line = f"比對基準：{snap_note}，前次篩選池 {snap.get('universe_size', '?')} 檔"
    else:
        y_bull = top10_by_score('yesterday', 'Long')
        y_bear = top10_by_score('yesterday', 'Short')
        prev_state = None
        basis_line = f"比對基準：當日資料的前一根 K 棒（{snap_note}）"
    
    p3_list = [tk for tk, d in data_dict.items() if "多3" in d['today']['BullPhase']]
    p3_list.sort(key=lambda x: data_dict[x]['today']['Long'], reverse=True)
    p6_list = [tk for tk, d in data_dict.items() if "多6" in d['today']['BullPhase']]
    p6_list.sort(key=lambda x: data_dict[x]['today']['Long'], reverse=True)

    # 市場寬度摘要：一次統計多空偏向、20MA 位階與關鍵階段家數
    total_n = len(valid_tickers)
    bull_bias_n = sum(1 for tk in valid_tickers if data_dict[tk]['today']['Bias'] == '多方')
    bear_bias_n = total_n - bull_bias_n
    bull_main_n = sum(1 for tk in valid_tickers if data_dict[tk]['today']['Long'] >= 75)
    bear_main_n = sum(1 for tk in valid_tickers if data_dict[tk]['today']['Short'] >= 75)
    above_ma20_n = sum(1 for tk in valid_tickers if data_dict[tk]['today']['Stance'] == '站上均線')
    above_ma20_pct = (above_ma20_n / total_n * 100) if total_n else 0.0
    bull_pct = (bull_bias_n / total_n * 100) if total_n else 0.0
    bear_pct = (bear_bias_n / total_n * 100) if total_n else 0.0
    if above_ma20_pct >= 65.0:
        regime_str = "偏多強勢"
    elif above_ma20_pct <= 35.0:
        regime_str = "偏空弱勢"
    else:
        regime_str = "震盪分化"
    b3_count = sum(1 for tk in valid_tickers if "空3" in data_dict[tk]['today']['BearPhase'])
    b6_count = sum(1 for tk in valid_tickers if "空6" in data_dict[tk]['today']['BearPhase'])
    breadth_lines = [
        f"📊 市場寬度摘要（運算池 {total_n} 檔｜市場體質：{regime_str}）",
        f"   多空分布：多方 {bull_bias_n} 檔 ({bull_pct:.1f}%，主攻 {bull_main_n}) vs 空方 {bear_bias_n} 檔 ({bear_pct:.1f}%，主攻 {bear_main_n})",
        f"   20MA位階：站上均線 {above_ma20_n} 檔 ({above_ma20_pct:.1f}%)",
        f"   關鍵階段：多3突破 {len(p3_list)}｜多6加速 {len(p6_list)}｜空3跌破 {b3_count}｜空6殺跌 {b6_count}",
    ]

    report_lines = []
    report_lines.append("【造浪多空轉折】")
    report_lines.append(f"資料日：{display_date}")
    report_lines.append(basis_line)
    report_lines.append(f"方向＝當日相對前一日收盤（死區 ±{DIR_DEADBAND}%）；"
                        f"階段名稱中的「－往上／－下跌」指的是相對 20MA 的位階，兩者定義不同。")
    report_lines.extend(breadth_lines)
    report_lines.append("")
    
    for ticker in valid_tickers:
        y = data_dict[ticker]['yesterday']
        t = data_dict[ticker]['today']
        # p = 狀態比對基準；存檔模式下為前次執行的紀錄，新進篩選池者為 None
        p = prev_state.get(ticker) if prev_state is not None else y
        data_dict[ticker]['prev'] = p

        events = []
        if ticker in t_bull and ticker not in y_bull: events.append("進入多方Top10")
        if ticker not in t_bull and ticker in y_bull: events.append("離開多方Top10")
        if ticker in t_bear and ticker not in y_bear: events.append("進入空方Top10")
        if ticker not in t_bear and ticker in y_bear: events.append("離開空方Top10")
        
        if p is None:
            # 前次存檔沒有這檔 —— 今日才通過價量門檻進入篩選池，無可比的昨日狀態
            events.append("新進篩選池")
        else:
            if p['Bias'] != t['Bias']:
                t_bias_level = "主攻" if (t['Long'] >= 75 or t['Short'] >= 75) else "候選"
                y_bias_level = "主攻" if (p['Long'] >= 75 or p['Short'] >= 75) else "候選"
                events.append(f"多空偏向：{p['Bias']}{y_bias_level} → {t['Bias']}{t_bias_level}")
            elif (p['Long'] < 75 and t['Long'] >= 75) and t['Bias'] == '多方':
                events.append("多空偏向：多方候選 → 多方主攻")
            elif (p['Short'] < 75 and t['Short'] >= 75) and t['Bias'] == '空方':
                events.append("多空偏向：空方候選 → 空方主攻")

            if p['Direction'] != t['Direction']:
                events.append(f"方向：{p['Direction']} → {t['Direction']}")

            if p['BullPhase'] != t['BullPhase'] and (p['BullPhase'] != "多0 無多方浪" or t['BullPhase'] != "多0 無多方浪"):
                events.append(f"多方階段：{p['BullPhase']} → {t['BullPhase']}")

            if p['BearPhase'] != t['BearPhase'] and (p['BearPhase'] != "空0 無空方浪" or t['BearPhase'] != "空0 無空方浪"):
                events.append(f"空方階段：{p['BearPhase']} → {t['BearPhase']}")
            
        is_top10_event = any("Top10" in e for e in events)
        is_phase_jump = any("階段" in e for e in events)
        
        # 儲存事件供匯出 CSV 使用
        data_dict[ticker]['events_str'] = "；".join(events) if events else ""

        # 造浪通知由兩類事件觸發：榜單進出，或多／空波浪階段改變。
        # 方向、偏向改變本身只有在伴隨階段變化或 Top10 事件時才輸出，
        # 避免整個市場因單日 RSI 小幅波動而大量報警。
        
        if is_top10_event or is_phase_jump:
            # 以當日收盤 K 棒 t 推算明日樞紐點支撐壓力
            s_pts, r_pts = calc_levels(t['High'], t['Low'], t['Close'],
                                       t['Low20'], t['High20'])
            
            if t['Bias'] == '多方':
                bias_str = "多方主攻" if t['Long'] >= 75 else "多方候選"
            else:
                bias_str = "空方主攻" if t['Short'] >= 75 else "空方候選"
            
            display_name = ticker_dict.get(ticker, ticker.split(".")[0])
            
            report_lines.append(
                f"{display_name}｜{bias_str}｜{t['Direction']} {t['PctChange']:+.2f}%")
            if events:
                report_lines.append("；".join(events))
            report_lines.append(f"股價 {t['Close']:.2f}｜明日支撐 {s_pts[0]}/{s_pts[1]}/{s_pts[2]}｜明日壓力 {r_pts[0]}/{r_pts[1]}/{r_pts[2]}")
            report_lines.append(f"Long {t['Long']:.2f}｜Short {t['Short']:.2f}｜Active {t['Active']:.2f}\n")
            
    # 前次在榜、今日已不在篩選池（停牌、跌破價量門檻、下市）的股票仍須回報離榜，
    # 否則它們會從報表上無聲消失。
    if prev_state is not None:
        gone = sorted({tk for tk in list(y_bull) + list(y_bear) if tk not in data_dict})
        for tk in gone:
            where = []
            if tk in y_bull: where.append("多方Top10")
            if tk in y_bear: where.append("空方Top10")
            nm = prev_state.get(tk, {}).get("name", tk.split(".")[0])
            report_lines.append(f"{nm}｜已離開篩選池")
            report_lines.append("離開" + "、".join(where) + "；今日未通過價量門檻或無資料")
            report_lines.append("")

    # 信用交易＋三大法人籌碼（證交所／櫃買）：查詢全池供 CSV 使用，不額外增加 API 請求
    all_codes = {tk.split(".")[0] for tk in valid_tickers}
    margin, margin_date, margin_days = {}, None, 0
    try:
        print("正在取得融資融券資料（首次需抓約 6 個交易日，之後有快取）...")
        margin, margin_date, margin_days = get_margin_metrics(target_dt, all_codes)
    except Exception as e:
        print(f"⚠️ 融資融券資料取得失敗，排行榜將不附信用資訊：{str(e)[:80]}")

    insti, insti_date, insti_days = {}, None, 0
    try:
        print("正在取得三大法人買賣超資料（首次需抓約 5 個交易日，之後有快取）...")
        insti, insti_date, insti_days = get_insti_metrics(target_dt, all_codes)
    except Exception as e:
        print(f"⚠️ 三大法人資料取得失敗，排行榜將不附法人資訊：{str(e)[:80]}")

    def margin_line(tk):
        if not margin_date:
            return
        report_lines.append("   └ " + format_margin(margin.get(tk.split(".")[0])))

    def insti_line(tk):
        if not insti_date:
            return
        report_lines.append("   └ " + format_insti(insti.get(tk.split(".")[0])))

    report_lines.append("=" * 40)
    report_lines.append("🏆 今日完整排行榜 🏆")
    report_lines.append("=" * 40)
    report_lines.extend(breadth_lines)
    if margin_date:
        note = f"（資料日 {margin_date}"
        if margin_date != target_dt:
            note += f"，{target_dt} 尚未公布，改用最近一日"
        if margin_days < 6:
            note += f"，僅取得 {margin_days} 個交易日，5 日增減以最舊一日為基準"
        report_lines.append(f"融資融券：張數單位{note}）")
    if insti_date:
        note = f"（資料日 {insti_date}"
        if insti_date != target_dt:
            note += f"，{target_dt} 尚未公布，改用最近一日"
        if insti_days < 5:
            note += f"，僅取得 {insti_days} 個交易日"
        report_lines.append(f"三大法人：張數單位{note}）")

    report_lines.append("\n📈 【多方 Long Top 10】")
    for tk in t_bull:
        t = data_dict[tk]['today']
        p_row = data_dict[tk].get('prev')
        prev_score = f"{p_row['Long']:.2f}" if p_row else "無"
        nm = ticker_dict.get(tk, tk.split(".")[0])
        status = "🌟新進榜" if "進入多方Top10" in data_dict[tk].get('events_str', '') else "蟬聯"
        report_lines.append(f"- {nm} (Long: {t['Long']:.2f} | 昨: {prev_score} - {status})")
        margin_line(tk)
        insti_line(tk)

    report_lines.append("\n📉 【空方 Short Top 10】")
    for tk in t_bear:
        t = data_dict[tk]['today']
        p_row = data_dict[tk].get('prev')
        prev_score = f"{p_row['Short']:.2f}" if p_row else "無"
        nm = ticker_dict.get(tk, tk.split(".")[0])
        status = "🌟新進榜" if "進入空方Top10" in data_dict[tk].get('events_str', '') else "蟬聯"
        report_lines.append(f"- {nm} (Short: {t['Short']:.2f} | 昨: {prev_score} - {status})")
        margin_line(tk)
        insti_line(tk)

    report_lines.append(f"\n💎 【底部突破轉強 (多3)】(共 {len(p3_list)} 檔)")
    for tk in p3_list:
        t = data_dict[tk]['today']
        nm = ticker_dict.get(tk, tk.split(".")[0])
        report_lines.append(f"- {nm} (Long: {t['Long']:.2f})")
        margin_line(tk)
        insti_line(tk)

    report_lines.append(f"\n🚀 【加速噴出階段 (多6)】(共 {len(p6_list)} 檔)")
    for tk in p6_list:
        t = data_dict[tk]['today']
        nm = ticker_dict.get(tk, tk.split(".")[0])
        report_lines.append(f"- {nm} (Long: {t['Long']:.2f})")
        margin_line(tk)
        insti_line(tk)

    print("\n".join(report_lines))
    # === 儲存全市場篩選運算資料（save_dir 已於載入比對基準時建立）===
    csv_path = os.path.join(save_dir, f"{display_date}_market_data.csv")
    
    csv_rows = []
    for ticker, d in data_dict.items():
        t = d['today']
        p_row = d.get('prev')   # 比對基準（存檔或前一根 K 棒）；新進池為 None
        code = ticker.split(".")[0]
        display_name = ticker_dict.get(ticker, code)
        m_row = margin.get(code)
        i_row = insti.get(code)
        csv_rows.append({
            '代號_名稱': display_name,
            '收盤價': t['Close'],
            'Long分數': round(t['Long'], 2),
            'Short分數': round(t['Short'], 2),
            '活躍度': round(t['Active'], 2),
            '多空偏向': t['Bias'],
            '方向': t['Direction'],
            '漲跌幅': t['PctChange'],
            '位階': t['Stance'],
            '多方階段': t['BullPhase'],
            '空方階段': t['BearPhase'],
            '今日觸發事件': d.get('events_str', ''),
            '昨日Long': round(p_row['Long'], 2) if p_row else '',
            '昨日Short': round(p_row['Short'], 2) if p_row else '',
            '量比': round(t['VolRatio'], 2),
            '20日均成交額(萬)': round(t['Turnover20'] / 10000.0, 1),
            '站上20MA幅度(%)': round(t['AbovePct'], 2) if pd.notna(t['AbovePct']) else '',
            '20MA斜率(%)': round(t['MA20Slope'], 2) if pd.notna(t['MA20Slope']) else '',
            '收盤振幅位置': round(t['ClosePos'], 2),
            '收紅K': 'Y' if t['IsRed'] else 'N',
            '融資5日(%)': round(m_row['m5'], 2) if m_row and m_row['m5'] is not None else '',
            '資使用率(%)': round(m_row['use'], 2) if m_row and m_row['use'] is not None else '',
            '券資比(%)': round(m_row['ratio'], 2) if m_row and m_row['ratio'] is not None else '',
            '融券5日(%)': round(m_row['s5'], 2) if m_row and m_row['s5'] is not None else '',
            '信用標籤': ' '.join(m_row['tags']) if m_row and m_row['tags'] else '',
            '外資今日(張)': i_row['f_1d'] if i_row else '',
            '投信今日(張)': i_row['t_1d'] if i_row else '',
            '自營今日(張)': i_row['d_1d'] if i_row else '',
            '法人5日合計(張)': i_row['tot_5d'] if i_row else '',
            '外資5日(張)': i_row['f_5d'] if i_row else '',
            '投信5日(張)': i_row['t_5d'] if i_row else '',
            '法人標籤': ' '.join(i_row['tags']) if i_row and i_row['tags'] else '',
        })
    df_csv = pd.DataFrame(csv_rows)
    df_csv.to_csv(csv_path, index=False, encoding='utf-8-sig')
    print(f"\n✅ 全市場 {len(df_csv)} 檔運算數據已儲存至：{csv_path}")

    snap_path = save_snapshot(save_dir, display_date, data_dict, ticker_dict, t_bull, t_bear)
    print(f"✅ 本次榜單與狀態已存檔，供下次比對：{snap_path}")
    pruned = prune_snapshots(save_dir, SNAPSHOT_KEEP_DAYS)
    if pruned:
        print(f"   已清理 {pruned} 份超過 {SNAPSHOT_KEEP_DAYS} 天的舊存檔")

if __name__ == "__main__":
    main()
