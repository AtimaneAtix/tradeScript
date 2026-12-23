import datetime as dt
import io
import os
import re
import time
import warnings

warnings.filterwarnings("ignore")

import urllib3

urllib3.disable_warnings()

import numpy as np
import pandas as pd
import requests
import yfinance as yf

SECTOR_ETF_MAP = {
    "Information Technology": "XLK",
    "Health Care": "XLV",
    "Financials": "XLF",
    "Consumer Discretionary": "XLY",
    "Communication Services": "XLC",
    "Industrials": "XLI",
    "Consumer Staples": "XLP",
    "Energy": "XLE",
    "Utilities": "XLU",
    "Real Estate": "XLRE",
    "Materials": "XLB",
}

# Nasdaq-100 Wikipedia sayfası ICB sınıflandırması kullanır -> GICS ana sektörüne çeviri
ICB_TO_GICS_SECTOR = {
    "Technology": "Information Technology",
    "Telecommunications": "Communication Services",
    "Health Care": "Health Care",
    "Financials": "Financials",
    "Real Estate": "Real Estate",
    "Consumer Discretionary": "Consumer Discretionary",
    "Consumer Staples": "Consumer Staples",
    "Industrials": "Industrials",
    "Basic Materials": "Materials",
    "Energy": "Energy",
    "Utilities": "Utilities",
}

SCANNER_VERSION = "v4.11"

# Trade plan & risk rules (v4.8-v4.11, backtested 2016-2026 in research/)
STOP_ATR_MULT = 2.5  # Hard stop = sinyal kapanışı - 2.5 x ATR14
EXIT_BDAYS_BEFORE_ER = 2  # Gerçek NYSE işlem günü bazında T-2 çıkış (eski: T-3 hafta içi)
POS_MAX_PCT = 25.0  # Tek pozisyon üst sınırı: hesabın en fazla %25'i (backtest POS_CAP ile uyumlu)
MIN_PULLBACK_ATR = 2.0  # 20G zirveden geri çekilme en az 2.0 x ATR14 olmalı
EPS_CUT_MIN_PCT = 1.0  # Eşleşen çeyrek EPS tahmini 30 günde en az %1 düşerse "kesinti" sayılır
# Sabit kâr hedefi yok: pozisyon stop olmazsa Exit_Date kapanışına kadar tutulur.
BELLWETHERS = ["MSFT", "AAPL", "NVDA", "GOOGL", "AMZN", "META", "TSLA"]
CACHE_FILE = "universe_cache.csv"
CUSTOM_TICKERS_FILE = "custom_tickers.txt"
SP500_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
NDX_URL = "https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies"


def clean_str(val):
  """NaN, None veya 'nan' metinlerini güvenli şekilde boş stringe çevirir."""
  if pd.isna(val) or val is None:
    return ""
  s = str(val).strip().lower()
  return "" if s in ["nan", "none", "null"] else s


def _has_word(text, words):
  """Kelime başında eşleşme: 'it' -> 'credit' içinde, 'gas' -> 'las vegas' içinde yakalanmaz."""
  return any(re.search(r"\b" + re.escape(w), text) for w in words)


def infer_sector_from_sub(sub_industry):
  """ICB sektörü bulunamayan Nasdaq-100 / özel hisseler için ana GICS sektörünü tahmin eder (yedek)."""
  sub = str(sub_industry).lower()
  # Önce çakışmaya açık özel ifadeler (sıra önemli)
  if _has_word(sub, ["reit", "real estate"]):
    return "Real Estate"
  if _has_word(sub, ["industrial gas", "chemical", "material", "mining", "metal"]):
    return "Materials"
  if _has_word(sub, ["gas utilit", "multi-utilit", "utilit", "water utilit"]):
    return "Utilities"
  if re.search(r"\bit\b", sub) or _has_word(
      sub, ["tech", "software", "semiconductor", "computer", "electronic", "hardware"]
  ):
    return "Information Technology"
  if _has_word(sub, ["health", "biotech", "pharma", "medical", "life sciences"]):
    return "Health Care"
  if _has_word(
      sub,
      ["bank", "financ", "insurance", "investment", "credit", "payment",
       "capital market", "exchange", "asset management"],
  ):
    return "Financials"
  if _has_word(
      sub,
      ["retail", "auto", "travel", "apparel", "restaurant", "hotel", "casino",
       "gaming", "leisure", "consumer discretionary", "e-commerce"],
  ):
    return "Consumer Discretionary"
  if _has_word(sub, ["food", "beverage", "soft drink", "household", "staple", "personal"]):
    return "Consumer Staples"
  if _has_word(
      sub,
      ["industrial", "aerospace", "defense", "machinery", "transport", "rail",
       "electrical"],
  ):
    return "Industrials"
  if _has_word(sub, ["energy", "oil", "gas"]):
    return "Energy"
  if _has_word(sub, ["electric"]):
    return "Utilities"
  return "Communication Services"


def map_subsector_etf(sector, sub_industry):
  sub = str(sub_industry).lower()
  if "semiconductor" in sub:
    return "SMH"
  if (
      "software" in sub
      or "it consulting" in sub
      or "internet services" in sub
      or "data processing" in sub
  ):
    return "IGV"
  if "biotechnology" in sub:
    return "XBI"
  if "bank" in sub or "brokerage" in sub:
    return "KBE"
  if "aerospace" in sub or "defense" in sub:
    return "ITA"
  if "homebuilding" in sub or "building products" in sub:
    return "ITB"
  if sector == "Energy" and ("oil" in sub or "gas" in sub):
    return "XOP"
  if "retail" in sub and sector != "Real Estate":
    return "XRT"
  return SECTOR_ETF_MAP.get(sector, "SPY")


def get_us_universe():
  """3 Katmanlı Evren Yükleyici: Canlı Wikipedia (StringIO) -> Otomatik Cache -> Yerel Yedek."""
  headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"}
  meta = {}

  # Katman 1: Wikipedia'dan io.StringIO ile güvenli çekim
  try:
    resp = requests.get(SP500_URL, headers=headers, timeout=15)
    sp_df = pd.read_html(io.StringIO(resp.text))[0]
    sp_df["Symbol"] = (
        sp_df["Symbol"].astype(str).str.replace(".", "-", regex=False)
    )
    for _, row in sp_df.iterrows():
      sym = str(row["Symbol"]).strip()
      sec = str(row["GICS Sector"]).strip()
      sub = str(row["GICS Sub-Industry"]).strip()
      meta[sym] = {
          "Sector": sec,
          "Sub_Industry": sub,
          "Sub_ETF": map_subsector_etf(sec, sub),
      }
  except Exception as e:
    print(f"      [!] Wikipedia S&P 500 okuma uyarısı: {e}")

  # Nasdaq-100: bileşen tablosu artık ayrı "List of NASDAQ-100 companies" sayfasında (ICB sınıflandırmalı)
  ndx_added = 0
  try:
    resp_ndx = requests.get(NDX_URL, headers=headers, timeout=15)
    tables = pd.read_html(io.StringIO(resp_ndx.text))
    tbl = next(
        (
            t
            for t in tables
            if ("Ticker" in t.columns or "Symbol" in t.columns) and len(t) >= 90
        ),
        None,
    )
    if tbl is None:
      raise ValueError("bileşen tablosu (Ticker/Symbol, ~100 satır) bulunamadı")
    col = "Ticker" if "Ticker" in tbl.columns else "Symbol"
    ind_col = next((c for c in tbl.columns if "Industry" in str(c)), None)
    sub_col = next(
        (c for c in tbl.columns if "Subsector" in str(c) or "Sub-Industry" in str(c)),
        None,
    )
    for _, row in tbl.iterrows():
      sym = str(row[col]).replace(".", "-").strip().upper()
      if sym in meta or not sym.replace("-", "").isalpha():
        continue
      industry = str(row[ind_col]).strip() if ind_col and pd.notna(row[ind_col]) else ""
      sub = str(row[sub_col]).strip() if sub_col and pd.notna(row[sub_col]) else industry
      sec = ICB_TO_GICS_SECTOR.get(industry) or infer_sector_from_sub(sub)
      meta[sym] = {
          "Sector": sec,
          "Sub_Industry": sub,
          "Sub_ETF": map_subsector_etf(sec, sub),
      }
      ndx_added += 1
  except Exception as e:
    print(f"      [!] Wikipedia Nasdaq-100 okuma uyarısı: {e}")
  if ndx_added == 0:
    print(
        "      [!] Nasdaq-100 listesinden hiç ek hisse eklenmedi (sayfa yapısı"
        " değişmiş olabilir)."
    )

  # Katman 2: Başarılıysa yerel önbelleği (universe_cache.csv) güncelle; başarısızsa önbellekten oku
  if len(meta) >= 400:
    try:
      cache_df = pd.DataFrame.from_dict(meta, orient="index").reset_index()
      cache_df.rename(columns={"index": "Symbol"}, inplace=True)
      cache_df.to_csv(CACHE_FILE, index=False)
    except Exception:
      pass
  elif os.path.exists(CACHE_FILE):
    print(f"      [i] Canlı liste eksik; yerel önbellek ({CACHE_FILE}) yükleniyor...")
    try:
      cache_df = pd.read_csv(CACHE_FILE)
      for _, row in cache_df.iterrows():
        sym = str(row["Symbol"]).strip()
        sec, sub = str(row["Sector"]), str(row["Sub_Industry"])
        meta[sym] = {
            "Sector": sec,
            "Sub_Industry": sub,
            # Eski önbellekteki ETF eşlemesi güncel kurallarla yeniden hesaplanır
            "Sub_ETF": map_subsector_etf(sec, sub),
        }
    except Exception as e:
      print(f"      [!] Önbellek okuma hatası: {e}")

  # Katman 3: İsteğe bağlı custom_tickers.txt varsa ekle
  # Desteklenen satır biçimleri: TICKER | TICKER,SUB_ETF | TICKER,SECTOR,SUB_INDUSTRY
  if os.path.exists(CUSTOM_TICKERS_FILE):
    try:
      with open(CUSTOM_TICKERS_FILE, "r", encoding="utf-8") as f:
        for line in f:
          raw = line.split("#", 1)[0].strip()
          if not raw:
            continue
          parts = [p.strip() for p in raw.split(",")]
          sym = parts[0].upper().replace(".", "-")
          if not sym or sym in meta or not sym.replace("-", "").isalpha():
            continue
          if len(parts) >= 3 and parts[1]:
            sec = parts[1]
            sub = parts[2] or "Custom"
            sub_etf = map_subsector_etf(sec, sub)
          elif len(parts) == 2 and parts[1]:
            sec = "Custom"
            sub = "Custom"
            sub_etf = parts[1].upper()
          else:
            sec = "Custom"
            sub = "Custom"
            sub_etf = "SPY"
          meta[sym] = {
              "Sector": sec,
              "Sub_Industry": sub,
              "Sub_ETF": sub_etf,
          }
    except Exception:
      pass

  return meta


def drop_phantom_bar(df):
  """Pre-market'te Yahoo'nun eklediği Volume=0 boş günlük mumu atar (VIX gibi hacimsiz seriler hariç)."""
  if "Volume" in df.columns and len(df) > 1:
    v = df["Volume"].fillna(0)
    if float(v.iloc[-1]) == 0 and float(v.iloc[-2]) > 0:
      return df.iloc[:-1]
  return df


def get_market_regime(data):
  try:
    spy_c = drop_phantom_bar(data["SPY"].dropna(subset=["Close"]))["Close"]
    vix_c = data["^VIX"]["Close"].dropna()
    spy_price = float(spy_c.iloc[-1])
    spy_50 = float(spy_c.rolling(50).mean().iloc[-1])
    vix_val = float(vix_c.iloc[-1])

    regime = "GREEN (Risk-On)"
    if vix_val >= 24.0 or spy_price < spy_50 * 0.985:
      regime = "RED (Risk-Off / High Volatility)"
    elif vix_val >= 20.0 or spy_price < spy_50:
      regime = "YELLOW (Choppy / Selective)"
    return regime, vix_val
  except Exception as e:
    print(f"      [!] Piyasa rejimi hesaplanamadı (SPY/^VIX verisi yok): {e}")
    return "UNKNOWN (SPY/VIX data unavailable)", float("nan")


_NYSE_HOLIDAY_CACHE = {}


def _easter_sunday(year):
  """Anonim Gregoryen algoritması ile Paskalya Pazarı (Good Friday hesabı için)."""
  a = year % 19
  b, c = divmod(year, 100)
  d, e = divmod(b, 4)
  f = (b + 8) // 25
  g = (b - f + 1) // 3
  h = (19 * a + b - d - g + 15) % 30
  i, k = divmod(c, 4)
  l = (32 + 2 * e + 2 * i - h - k) % 7
  m = (a + 11 * h + 22 * l) // 451
  month, day = divmod(h + l - 7 * m + 114, 31)
  return dt.date(year, month, day + 1)


def _observed_holiday(d):
  if d.weekday() == 5:
    return d - dt.timedelta(days=1)
  if d.weekday() == 6:
    return d + dt.timedelta(days=1)
  return d


def _nth_weekday(year, month, weekday, n):
  first = dt.date(year, month, 1)
  offset = (weekday - first.weekday()) % 7
  return first + dt.timedelta(days=offset + 7 * (n - 1))


def _last_weekday(year, month, weekday):
  nxt = dt.date(year + 1, 1, 1) if month == 12 else dt.date(year, month + 1, 1)
  last = nxt - dt.timedelta(days=1)
  return last - dt.timedelta(days=(last.weekday() - weekday) % 7)


def get_nyse_holidays(year):
  """Yıla ait resmi NYSE tatillerini döndürür (ek kütüphane gerektirmez, SPY ile %100 uyumlu)."""
  if year in _NYSE_HOLIDAY_CACHE:
    return _NYSE_HOLIDAY_CACHE[year]
  hols = set()
  # Yılbaşı: Cumartesiye denk gelirse önceki Cuma (31 Aralık) NYSE açık kalır (NYSE Rule 7.2)
  nyd = dt.date(year, 1, 1)
  if nyd.weekday() == 6:
    hols.add(dt.date(year, 1, 2))
  elif nyd.weekday() < 5:
    hols.add(nyd)
  hols.add(_nth_weekday(year, 1, 0, 3))  # MLK Jr. Day
  hols.add(_nth_weekday(year, 2, 0, 3))  # Presidents' Day
  hols.add(_easter_sunday(year) - dt.timedelta(days=2))  # Good Friday
  hols.add(_last_weekday(year, 5, 0))  # Memorial Day
  if year >= 2022:
    hols.add(_observed_holiday(dt.date(year, 6, 19)))  # Juneteenth
  hols.add(_observed_holiday(dt.date(year, 7, 4)))  # Independence Day
  hols.add(_nth_weekday(year, 9, 0, 1))  # Labor Day
  hols.add(_nth_weekday(year, 11, 3, 4))  # Thanksgiving Day
  hols.add(_observed_holiday(dt.date(year, 12, 25)))  # Christmas Day
  if year == 2018:
    hols.add(dt.date(2018, 12, 5))
  elif year == 2025:
    hols.add(dt.date(2025, 1, 9))
  _NYSE_HOLIDAY_CACHE[year] = hols
  return hols


def nyse_trading_days(start_ts, end_ts):
  """[start_ts, end_ts] kapalı aralığındaki gerçek NYSE işlem günlerini döndürür."""
  s_ts = pd.Timestamp(start_ts).normalize()
  e_ts = pd.Timestamp(end_ts).normalize()
  if e_ts < s_ts:
    return pd.DatetimeIndex([])
  hols = set()
  for y in range(s_ts.year, e_ts.year + 1):
    hols |= get_nyse_holidays(y)
  bdays = pd.bdate_range(s_ts, e_ts, freq="B")
  return pd.DatetimeIndex([d for d in bdays if d.date() not in hols])


def last_completed_session(now_ny):
  """Kapanışı kesinleşmiş son NYSE seansı: 16:00 ET'den önce önceki işlem günü, sonra bugün."""
  today = now_ny.tz_localize(None).normalize()
  days = nyse_trading_days(today - pd.Timedelta(days=10), today)
  if days[-1] == today and now_ny.hour < 16:
    days = days[:-1]
  return days[-1]


def find_stale_bar(idx, expected):
  """Beklenen seansın barı varsa None, yoksa hesapta kullanılan son barın tarihini döndürür."""
  dates = pd.DatetimeIndex(idx)
  if dates.tz is not None:
    dates = dates.tz_localize(None)
  dates = dates.normalize()
  return None if expected in dates else dates[-1]


def print_stale_warning(stale, n_checked, expected):
  """Yahoo son kapanışı eksik gönderdiyse terminalde uyarır (tarama durmaz, CSV yine yazılır)."""
  if not stale:
    return
  syms = sorted(stale)
  print(
      f"\n[!] STALE DATA: {len(syms)}/{n_checked} symbols are missing the expected"
      f" {expected:%Y-%m-%d} close (last bar used:"
      f" {max(stale.values()):%Y-%m-%d}). Symbols: {', '.join(syms[:10])}"
      + (" ..." if len(syms) > 10 else "")
      + "\n    Price, RSI, stop and score may belong to an older session. Yahoo may be"
      " late updating its data: run the scanner again in 30-60 min."
  )


def compute_nyse_exit_and_hold(today_naive, next_er_naive, exit_bdays):
  """Bilançodan exit_bdays gerçek NYSE seansı önceki çıkış gününü ve elde tutma süresini hesaplar."""
  lookback_start = next_er_naive - pd.Timedelta(days=max(25, exit_bdays * 5))
  pre_er_days = nyse_trading_days(
      lookback_start, next_er_naive - pd.Timedelta(days=1)
  )
  if len(pre_er_days) < exit_bdays:
    return None, -99
  planned_exit = pre_er_days[-exit_bdays].normalize()
  if planned_exit >= today_naive:
    hold_days = len(nyse_trading_days(today_naive, planned_exit))
  else:
    hold_days = -len(nyse_trading_days(planned_exit, today_naive)) + 1
  return planned_exit, int(hold_days)


def normalize_ny_dates(idx):
  """DatetimeIndex'i America/New_York zaman dilimine göre normalize edip tz-naive (00:00:00) yapar."""
  dt_idx = pd.to_datetime(idx)
  if dt_idx.tz is None:
    dt_idx = dt_idx.tz_localize(
        "America/New_York", ambiguous="NaT", nonexistent="NaT"
    )
  else:
    dt_idx = dt_idx.tz_convert("America/New_York")
  return dt_idx.tz_localize(None).normalize()


def extract_er_time_map(raw_idx):
  """Yahoo bilanço saatinden BMO (01:00-09:59 ET), AMC (>=16:00 ET) veya TBD bilgisini çıkarır."""
  dt_idx = pd.to_datetime(raw_idx)
  if dt_idx.tz is None:
    dt_idx = dt_idx.tz_localize(
        "America/New_York", ambiguous="NaT", nonexistent="NaT"
    )
  else:
    dt_idx = dt_idx.tz_convert("America/New_York")
  time_map = {}
  for ts in dt_idx.dropna():
    day_naive = ts.tz_localize(None).normalize()
    if day_naive in time_map:
      continue
    hr = ts.hour
    if 1 <= hr <= 9:
      time_map[day_naive] = "BMO"
    elif hr >= 16:
      time_map[day_naive] = "AMC"
    else:
      time_map[day_naive] = "TBD"
  return time_map


def evaluate_eps_revision(tk, next_er_est):
  """Yaklaşan bilançonun EPS tahminiyle eşleşen çeyrek satırında (0q/+1q) 30G kesinti kontrolü yapar."""
  try:
    trend = tk.eps_trend
    if trend is None or trend.empty:
      return False, np.nan
    cand_rows = [q for q in ("0q", "+1q") if q in trend.index]
    if not cand_rows:
      return False, np.nan

    chosen_q = None
    if pd.notna(next_er_est):
      best_diff = float("inf")
      # Takvim sayfasındaki EPS tahmini aynı konsensüsün 2 ondalığa yuvarlanmış halidir
      tol = max(0.02, 0.03 * abs(float(next_er_est)))
      for q in cand_rows:
        cur_val = pd.to_numeric(trend.loc[q, "current"], errors="coerce")
        if pd.notna(cur_val):
          diff = abs(float(cur_val) - float(next_er_est))
          if diff <= tol and diff < best_diff:
            best_diff = diff
            chosen_q = q
      # Yahoo'nun 0q/+1q satırı yaklaşan bilanço çeyreğiyle uyuşmuyorsa yanlış çeyreği denetleme
      if chosen_q is None:
        return False, np.nan
    elif "0q" in trend.index:
      chosen_q = "0q"
    else:
      return False, np.nan

    cur_e = pd.to_numeric(trend.loc[chosen_q, "current"], errors="coerce")
    prev_e = pd.to_numeric(trend.loc[chosen_q, "30daysAgo"], errors="coerce")
    if pd.isna(cur_e) or pd.isna(prev_e):
      return False, np.nan
    cur_e, prev_e = float(cur_e), float(prev_e)
    if abs(prev_e) >= 0.05:
      eps_chg_pct = (cur_e - prev_e) / abs(prev_e) * 100.0
      return eps_chg_pct <= -EPS_CUT_MIN_PCT, eps_chg_pct
    return (cur_e - prev_e) <= -0.01, np.nan
  except Exception:
    return False, np.nan


def get_distinct_past_4_quarters(ed_df, today_naive, min_gap_days=35):
  """Aynı çeyreğe ait mükerrer/yakın tarihli satırları filtreleyerek gerçek son 4 çeyreği döndürür."""
  past = (
      ed_df[ed_df.index < today_naive]
      .sort_index(ascending=False)
      .dropna(subset=["Surprise(%)"])
  )
  if past.empty:
    return pd.Series(dtype=float)

  distinct_surprises = []
  last_accepted_date = None
  for dt_idx, row in past.iterrows():
    if (
        last_accepted_date is None
        or (last_accepted_date - dt_idx).days >= min_gap_days
    ):
      distinct_surprises.append(float(row["Surprise(%)"]))
      last_accepted_date = dt_idx
      if len(distinct_surprises) == 4:
        break
  return pd.Series(distinct_surprises)


def fetch_verified_fundamentals(tk, curr_price):
  """tk.info eksik dönerse yedek tablolardan gerçek büyüme ve hedef fiyat verisini çeker."""
  info_dict = {}
  try:
    info_dict = tk.info or {}
  except Exception:
    info_dict = {}

  # 1. Revenue Growth (Önce info, yoksa quarterly_income_stmt üzerinden YoY hesap)
  rev_growth = info_dict.get("revenueGrowth", None)
  if rev_growth is None or pd.isna(rev_growth):
    try:
      q_inc = tk.quarterly_income_stmt
      if q_inc is not None and not q_inc.empty and "Total Revenue" in q_inc.index:
        revs = q_inc.loc["Total Revenue"].dropna()
        if len(revs) >= 5 and float(revs.iloc[4]) > 0:
          rev_growth = (float(revs.iloc[0]) / float(revs.iloc[4])) - 1.0
    except Exception:
      rev_growth = None

  # 2. Target Mean Price (Önce info, yoksa analyst_price_targets)
  target_price = info_dict.get("targetMeanPrice", None)
  if target_price is None or pd.isna(target_price) or float(target_price) <= 0:
    try:
      apt = tk.analyst_price_targets
      if isinstance(apt, dict) and apt.get("mean"):
        target_price = float(apt.get("mean"))
    except Exception:
      target_price = None

  if rev_growth is None or pd.isna(rev_growth):
    return None, None
  if target_price is None or pd.isna(target_price) or float(target_price) <= 0:
    return None, None

  rev_growth_pct = round(float(rev_growth) * 100, 1)
  target_upside_pct = round(((float(target_price) / curr_price) - 1.0) * 100, 1)
  return rev_growth_pct, target_upside_pct


def get_bellwether_earnings(today_naive):
  bw_dates = {}
  for bw in BELLWETHERS:
    try:
      ed = yf.Ticker(bw).get_earnings_dates(limit=8)
      if ed is not None and not ed.empty:
        ed = ed.copy()
        ed.index = normalize_ny_dates(ed.index)
        future = ed[ed.index >= today_naive].sort_index(ascending=True)
        if not future.empty:
          bw_dates[bw] = future.index[0]
    except Exception:
      continue
  return bw_dates


def evaluate_analyst_21d(tk, today_naive, curr_price, target_upside_pct):
  """Büyüklüğe duyarlı (Magnitude-Weighted) ve kurum bazında netleştirilmiş 21D analist puanlaması."""
  try:
    try:
      ud = tk.upgrades_downgrades
    except Exception as e:
      # yfinance hiç geçmiş olmayan hisse için istisna fırlatır -> bu bir hata değil, sessizlik
      if "no upgrade/downgrade history" in str(e).lower():
        return 0, "Quiet"
      raise
    if ud is None or ud.empty:
      return 0, "Quiet"

    ud = ud.copy()
    ud.index = pd.to_datetime(ud.index)
    # yfinance GradeDate'i tz-naive UTC verir -> New York gününe çevir
    if ud.index.tz is None:
      ud.index = ud.index.tz_localize("UTC")
    ud.index = ud.index.tz_convert("America/New_York").tz_localize(None)
    cutoff = today_naive - pd.Timedelta(days=21)
    recent = ud[ud.index >= cutoff].sort_index(ascending=False)
    if recent.empty:
      return 0, "Quiet"

    buy_words = [
        "buy",
        "outperform",
        "overweight",
        "strong",
        "positive",
        "add",
        "accumulate",
        "top pick",
    ]
    sell_words = [
        "sell",
        "underperform",
        "underweight",
        "reduce",
        "negative",
    ]
    hold_words = [
        "neutral",
        "hold",
        "equal-weight",
        "equal weight",
        "market perform",
        "sector perform",
        "in-line",
        "inline",
        "peer perform",
        "sector weight",
        "market weight",
    ]
    # Alt-string olarak aranamayacak notlar ("perform" -> "outperform" içinde de geçer)
    hold_exact = {"perform", "mixed"}

    seen_firms = set()
    net_score = 0
    has_severe_bear = False
    events = []  # (event_pts, note)

    for i, (_, r) in enumerate(recent.iterrows()):
      firm_raw = clean_str(r.get("Firm"))
      firm = firm_raw.title()[:10].strip() if firm_raw else "Firm"
      # Tekilleştirme tam kurum adıyla; isimsiz satırlar birbirini ezmez
      firm_key = firm_raw if firm_raw else f"_unnamed_{i}"
      if firm_key in seen_firms:
        continue
      seen_firms.add(firm_key)

      act = clean_str(r.get("Action"))
      to_g = clean_str(r.get("ToGrade"))
      from_g = clean_str(r.get("FromGrade"))
      cur_pt = pd.to_numeric(r.get("currentPriceTarget", np.nan), errors="coerce")
      pri_pt = pd.to_numeric(r.get("priorPriceTarget", np.nan), errors="coerce")
      # Yahoo hedef verilmeyen satırlarda 0 yazar -> eksik veri say (sahte -%100 kesinti olmasın)
      if pd.notna(cur_pt) and cur_pt <= 0:
        cur_pt = np.nan

      active_grade = to_g if to_g else from_g
      is_hold = active_grade in hold_exact or any(
          w in active_grade for w in hold_words
      )
      is_buy = (not is_hold) and (
          any(w in active_grade for w in buy_words)
          or (act == "main" and active_grade == "" and target_upside_pct >= 15.0)
      )
      is_sell = any(w in active_grade for w in sell_words)

      event_pts = 0
      note = None
      if "down" in act or is_sell:
        event_pts = -7
        has_severe_bear = True
        # Gerçek not düşürme ile mevcut Sell/Underweight notunun teyidi ayrı etiketlenir
        note = f"Downgrade({firm})" if "down" in act else f"Sell_Rating({firm})"
      elif pd.notna(cur_pt) and pd.notna(pri_pt) and pri_pt > 0:
        pt_chg_pct = ((cur_pt - pri_pt) / pri_pt) * 100.0
        if cur_pt < pri_pt:
          if is_buy and (cur_pt >= curr_price * 1.10):
            if pt_chg_pct >= -5.0:
              event_pts = -1
            elif pt_chg_pct >= -12.0:
              event_pts = -3
            else:
              event_pts = -5
            note = f"PT_Trim_Buy({firm}:${int(pri_pt)}->${int(cur_pt)}[{pt_chg_pct:.0f}%])"
          else:
            event_pts = -7 if pt_chg_pct <= -10.0 else -5
            has_severe_bear = True
            note = f"PT_Cut_Hold({firm}:${int(pri_pt)}->${int(cur_pt)}[{pt_chg_pct:.0f}%])"
        elif cur_pt > pri_pt:
          if pt_chg_pct >= 10.0:
            event_pts = 4
          elif pt_chg_pct >= 3.0:
            event_pts = 3
          else:
            event_pts = 1
          note = f"PT_Hike({firm}:${int(pri_pt)}->${int(cur_pt)}[+{pt_chg_pct:.0f}%])"
      elif "up" in act or ("init" in act and is_buy):
        event_pts = 3
        note = f"Upgrade({firm})" if "up" in act else f"Init_Buy({firm})"

      net_score += event_pts
      if note:
        events.append((event_pts, note))

    if not events:
      return 0, "Maintained"

    if has_severe_bear:
      final_mod = max(-7, min(-3, net_score))
    else:
      final_mod = max(-7, min(3, net_score))

    # Önce olumsuz olaylar (en sert önce), sonra olumlu olaylar -> skoru düşüren olay asla gizlenmez
    negatives = sorted([e for e in events if e[0] < 0], key=lambda e: e[0])
    positives = sorted([e for e in events if e[0] >= 0], key=lambda e: -e[0])
    ordered = [n for _, n in negatives + positives]
    shown = ordered[:3]
    if len(ordered) > 3:
      shown.append(f"+{len(ordered) - 3} more")
    return final_mod, "; ".join(shown)
  except Exception as e:
    return 0, f"Error({type(e).__name__})"


def _tier_pts(x, best_max, mid_max, pts):
  """Lower value is better: x <= best_max -> pts[0], x <= mid_max -> pts[1], else pts[2]."""
  if pd.isna(x):
    return pts[2]
  return pts[0] if x <= best_max else (pts[1] if x <= mid_max else pts[2])


def compute_setup_score_breakdown(row, analyst_mod):
  """Returns (P1_Tech_32, P2_SecFlow_30, P3_Fund_8, Setup_Score_70).

  v4.11: P1 and P2 preserve the exact frozen 2016-22 tercile cut-offs and equal
  10-point spreads (5 pts/step) validated on 2023-26 (research/scoring_test.py).
  Unvalidated/negative-IC P3 ranking points (Rev_Growth, Beats_4Q, Avg_Surp) are
  removed from ranking (kept strictly as Stage-2 binary gates), leaving only a
  modest Target_Upside_% bonus (P3_Fund_8, max 8) + Analyst_Mod [-7, +3].
  """
  # Pillar 1: Pullback depth (max 32) — less overbought + less extended prior run-up
  rsi_pts = _tier_pts(row["RSI_14"], 38.75, 43.10, (16, 11, 6))
  mom_pts = _tier_pts(row["Mom_6M_%"], 11.81, 22.96, (16, 11, 6))
  p1_tech = rsi_pts + mom_pts

  # Pillar 2: Sector dislocation + entry state (max 30)
  sec_pts = _tier_pts(row["SubETF_10D_%"], -4.12, -1.20, (15, 10, 5))
  trig_pts = 15 if row["Trigger_Status"] == "Knife_Wait" else 5
  p2_secflow = sec_pts + trig_pts

  # Pillar 3: Consensus target upside (max 8; Beats/RevGrowth stay as Stage-2 gates)
  tu = row["Target_Upside_%"]
  p3_fund = (
      8
      if pd.notna(tu) and tu >= 20.0
      else (5 if pd.notna(tu) and tu >= 12.0 else 2)
  )

  total_70 = min(70, max(0, p1_tech + p2_secflow + p3_fund + analyst_mod))
  return p1_tech, p2_secflow, p3_fund, total_70


def run_scanner(
    min_drop=-0.22,
    max_drop=-0.04,
    max_rsi=48,
    min_beats=3,
):
  today_naive = (
      pd.Timestamp.now(tz="America/New_York").tz_localize(None).normalize()
  )
  today_str = today_naive.strftime("%Y-%m-%d")
  print(
      f"=== US PRE-EARNINGS DISLOCATION SCANNER {SCANNER_VERSION} ({today_str}) ==="
  )

  now_ny = pd.Timestamp.now(tz="America/New_York")
  ny_minutes = now_ny.hour * 60 + now_ny.minute
  if now_ny.weekday() < 5 and 570 <= ny_minutes < 960:
    print(
        "      [!] Piyasa şu an açık (09:30-16:00 ET): bugünün mumu henüz"
        " tamamlanmadı; RSI/Trigger/CMF kısmi gün verisiyle hesaplanır."
        " En temiz sonuç için pre-market veya kapanış sonrası çalıştırın."
    )

  universe = get_us_universe()
  tickers = list(universe.keys())
  sub_etfs = list(set(info["Sub_ETF"] for info in universe.values()))
  all_etfs = list(
      set(sub_etfs + list(SECTOR_ETF_MAP.values()) + ["SPY", "QQQ", "^VIX"])
  )
  all_symbols = list(set(tickers + all_etfs))

  print(
      f"[1/3] Downloading price data & macro indicators for {len(tickers)}"
      " stocks..."
  )
  data = yf.download(
      all_symbols,
      period="1y",
      interval="1d",
      group_by="ticker",
      progress=False,
      threads=True,
  )

  # --- FAILED TICKERS SEQUENTIAL RETRY (public DataFrame check + fallback) ---
  loaded_lvl0 = (
      set(data.columns.get_level_values(0))
      if isinstance(data.columns, pd.MultiIndex)
      else set()
  )
  missing_or_empty = [
      s
      for s in all_symbols
      if s not in loaded_lvl0
      or "Close" not in data[s].columns
      or data[s]["Close"].notna().sum() == 0
  ]
  failed_tickers = sorted(
      set(missing_or_empty) | set(getattr(yf.shared, "_ERRORS", {}).keys())
  )
  if failed_tickers:
    print(
        f"      -> {len(failed_tickers)} hisse ilk denemede düşmedi, tek tek"
        f" tekrar çekiliyor: {failed_tickers}"
    )
    time.sleep(2)
    retry_data = yf.download(
        failed_tickers,
        period="1y",
        interval="1d",
        group_by="ticker",
        threads=False,
        progress=False,
    )
    recovered = []
    if retry_data is not None and not retry_data.empty:
      # yfinance 1.x tek hisse için de (Ticker, Price) MultiIndex döndürür
      is_multi = isinstance(retry_data.columns, pd.MultiIndex)
      for t in failed_tickers:
        try:
          if is_multi:
            if t not in retry_data.columns.get_level_values(0):
              continue
            sub = retry_data[t]
          else:
            sub = retry_data
          sub = sub.reindex(data.index)
          if "Close" not in sub.columns or sub["Close"].notna().sum() == 0:
            continue
          # Kolon kolon yaz: hem mevcut (NaN) hem de hiç olmayan ticker için çalışır
          for col in sub.columns:
            data[(t, col)] = sub[col]
          recovered.append(t)
        except Exception as e:
          print(f"      [!] {t} tekrar verisi yazılamadı: {e}")
    print(
        f"      -> Tekrar denemede kurtarılan: {len(recovered)}/{len(failed_tickers)}"
        + (f" {recovered}" if recovered else "")
    )

  market_regime, vix_val = get_market_regime(data)
  print(f"      Macro Market Regime: {market_regime} (^VIX: {vix_val:.1f})")

  # Veri tazeliği: her sembolde kapanmış son NYSE seansının barı var mı?
  expected_session = last_completed_session(now_ny)
  stale = {}  # sembol -> hesapta kullanılan son barın tarihi
  n_checked = 0

  etf_10d_ret = {}
  for etf in all_etfs:
    try:
      # Hisse tarafındaki pre-market boş mum temizliğinin aynısı (10G getiriler aynı güne bitsin)
      c = drop_phantom_bar(data[etf].dropna(subset=["Close"]))["Close"]
      etf_10d_ret[etf] = (float(c.iloc[-1]) / float(c.iloc[-11])) - 1.0
      n_checked += 1
      last_bar = find_stale_bar(c.index, expected_session)
      if last_bar is not None:
        stale[etf] = last_bar
    except Exception:
      etf_10d_ret[etf] = 0.0

  pullbacks = []
  tech_errors = []
  for t in tickers:
    try:
      if t not in data:
        continue
      df = data[t].dropna(subset=["Close", "High", "Low", "Open"]).copy()
      if len(df) < 200:
        continue
      df["Volume"] = df["Volume"].fillna(0)

      if float(df["Volume"].iloc[-1]) == 0 and len(df) > 201:
        df = df.iloc[:-1]

      n_checked += 1
      last_bar = find_stale_bar(df.index, expected_session)
      if last_bar is not None:
        stale[t] = last_bar

      close, open_p, high, low, vol = (
          df["Close"],
          df["Open"],
          df["High"],
          df["Low"],
          df["Volume"],
      )
      curr_price = float(close.iloc[-1])
      prev_price = float(close.iloc[-2])

      sma_50 = float(close.rolling(50).mean().iloc[-1])
      sma_100 = float(close.rolling(100).mean().iloc[-1])
      sma_200_series = close.rolling(200).mean()
      sma_200 = float(sma_200_series.iloc[-1])
      sma_200_prev = (
          float(sma_200_series.iloc[-21])
          if len(df) >= 220 and pd.notna(sma_200_series.iloc[-21])
          else float(sma_200_series.dropna().iloc[0])
      )

      ret_10d = (curr_price / float(close.iloc[-11])) - 1.0
      ret_20d = (curr_price / float(close.iloc[-21])) - 1.0
      prev_ret_10d = (prev_price / float(close.iloc[-12])) - 1.0
      high_20d = float(high.iloc[-20:].max())
      upside_to_high = ((high_20d / curr_price) - 1.0) * 100

      tr = pd.concat(
          [
              high - low,
              (high - close.shift()).abs(),
              (low - close.shift()).abs(),
          ],
          axis=1,
      ).max(axis=1)
      atr_14 = float(tr.rolling(14).mean().iloc[-1])
      atr_pct = (atr_14 / curr_price) * 100
      if atr_pct < 1.6:
        continue
      pullback_atr = (high_20d - curr_price) / atr_14 if atr_14 > 0 else 0.0

      delta = close.diff()
      gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
      loss = (
          (-delta.clip(upper=0))
          .ewm(alpha=1 / 14, adjust=False)
          .mean()
          .replace(0, 1e-10)
      )
      rs = gain / loss
      rsi_14 = float(100 - (100 / (1 + rs.iloc[-1])))

      vs_50 = ((curr_price / sma_50) - 1.0) * 100
      in_pullback = (
          (min_drop <= ret_20d <= max_drop)
          or (min_drop <= ret_10d <= max_drop)
          or (min_drop <= prev_ret_10d <= -0.06 and ret_10d <= -0.02)
      )
      if not (
          (curr_price > sma_200)
          and (sma_200 > sma_200_prev)
          and (-10.0 <= vs_50 <= 4.0)
          and in_pullback
          and (rsi_14 <= max_rsi)
          and (upside_to_high >= 6.0)
          and (pullback_atr >= MIN_PULLBACK_ATR)
      ):
        continue

      vol_5d = float(vol.iloc[-5:].mean())
      vol_20d = (
          float(vol.iloc[-25:-5].mean()) if len(vol) >= 25 else float(vol.mean())
      )
      vol_ratio = vol_5d / vol_20d if vol_20d > 0 else 1.0
      # 6 aylık momentum, son 1 ay hariç (t-126 -> t-21): önceki yükselişin ne kadar uzadığı
      mom_6m = (float(close.iloc[-22]) / float(close.iloc[-127]) - 1.0) * 100

      hl_range = (high - low).replace(0, np.nan)
      mfm = ((close - low) - (high - close)) / hl_range
      mfv = mfm.fillna(0) * vol
      vol_10d_sum = float(vol.iloc[-10:].sum())
      cmf_10d = (
          float(mfv.iloc[-10:].sum() / vol_10d_sum) if vol_10d_sum > 0 else 0.0
      )

      if cmf_10d > 0.08:
        inst_footprint = "Accumulating"
      elif vol_ratio <= 0.92 and cmf_10d >= -0.15:
        inst_footprint = "Quiet_DryUp"
      elif cmf_10d < -0.18 and vol_ratio >= 1.25:
        inst_footprint = "Dumping"
      else:
        inst_footprint = "Neutral"

      c_today, o_today, h_today, l_today = (
          float(close.iloc[-1]),
          float(open_p.iloc[-1]),
          float(high.iloc[-1]),
          float(low.iloc[-1]),
      )
      c_prev, l_prev = float(close.iloc[-2]), float(low.iloc[-2])
      day_range_pos = (
          (c_today - l_today) / (h_today - l_today)
          if (h_today - l_today) > 0
          else 0.5
      )
      mfm_today = float(mfm.iloc[-1]) if pd.notna(mfm.iloc[-1]) else 0.0

      if (
          c_today > o_today
          and c_today > c_prev
          and inst_footprint != "Dumping"
      ):
        trigger_status = "Day1_Turn"
      elif (
          day_range_pos >= 0.48
          and mfm_today > 0
          and inst_footprint != "Dumping"
          and (l_today >= l_prev * 0.995 or c_today >= sma_50 * 0.98)
      ):
        trigger_status = "Exhaustion_Buy"
      elif l_today >= l_prev:
        trigger_status = "Stabilizing"
      else:
        trigger_status = "Knife_Wait"

      hard_stop = round(curr_price - (STOP_ATR_MULT * atr_14), 2)
      risk_pct = round(((curr_price - hard_stop) / curr_price) * 100, 2)
      # Hesabın %1'ini riske ederken pozisyonun hesap içindeki payı (üst sınır: %25)
      pos_pct_1r = (
          min(POS_MAX_PCT, round(100.0 / risk_pct, 1)) if risk_pct > 0 else 0.0
      )

      info = universe[t]
      sub_etf = info["Sub_ETF"]
      sub_10d = etf_10d_ret.get(sub_etf, 0.0)

      pullbacks.append({
          "Ticker": t,
          "Sub_ETF": sub_etf,
          "Price": round(curr_price, 2),
          "ATR_%": round(atr_pct, 1),
          "Pullback_ATR": round(pullback_atr, 2),
          "10D_Ret_%": round(ret_10d * 100, 2),
          "SubETF_10D_%": round(sub_10d * 100, 2),
          "Vs_SubETF_10D_%": round((ret_10d - sub_10d) * 100, 2),
          "RSI_14": round(rsi_14, 1),
          "Mom_6M_%": round(mom_6m, 1),
          "Vs_50SMA_%": round(vs_50, 1),
          "Vs_100SMA_%": round(((curr_price / sma_100) - 1.0) * 100, 1),
          "Upside_20D_High_%": round(upside_to_high, 1),
          "Vol_Ratio_5D": round(vol_ratio, 2),
          "CMF_10D": round(cmf_10d, 2),
          "Inst_Footprint": inst_footprint,
          "Trigger_Status": trigger_status,
          "Hard_Stop_Price": hard_stop,
          "Risk_%": risk_pct,
          "Pos_%_per_1%_Risk": pos_pct_1r,
      })
    except Exception as e:
      tech_errors.append(f"{t}({type(e).__name__})")
      continue

  if tech_errors:
    print(
        f"      [!] Teknik hesaplamada hata veren {len(tech_errors)} hisse"
        f" atlandı: {', '.join(tech_errors[:15])}"
        + (" ..." if len(tech_errors) > 15 else "")
    )
  print_stale_warning(stale, n_checked, expected_session)
  print(
      f"[2/3] {len(pullbacks)} passed technicals. Auditing Earnings, Revenue"
      " Growth, Bellwethers & 21D Analyst Actions..."
  )
  bw_dates = get_bellwether_earnings(today_naive)
  bw_missing = [bw for bw in BELLWETHERS if bw not in bw_dates]
  if bw_missing:
    print(
        "      [!] Bellwether bilanço tarihi alınamadı: "
        f"{', '.join(bw_missing)} -> çakışma yoksa BW_Overlap 'Unverified' yazılır."
    )
  candidates = []

  drop_stats = {
      "er_window": 0,
      "beats_surp": 0,
      "eps_cut": 0,
      "fund_missing": 0,
      "fund_target": 0,
      "api_err": 0,
  }
  er_debug_notes = []
  rejects = []  # v4.10: her elenen aday sebebi ve değerleriyle loglanır (ileri takip için)

  def data_warning(row_):
    """CSV notu: hissenin veya sektör ETF'inin son kapanışı eksikse {'Data_Warning': ...}."""
    old = [s for s in (row_["Ticker"], row_["Sub_ETF"]) if s in stale]
    if not old:
      return {}
    used = " ".join(f"{s}={stale[s]:%Y-%m-%d}" for s in old)
    return {"Data_Warning": (
        f"STALE DATA: expected {expected_session:%Y-%m-%d} close; last bar used"
        f" {used}; rerun later"
    )}

  def reject(row_, reason, **vals):
    vals.update(data_warning(row_))
    rejects.append({
        "Ticker": row_["Ticker"], "Reason": reason, "Price": row_["Price"],
        "RSI_14": row_["RSI_14"], "Trigger_Status": row_["Trigger_Status"],
        "Hard_Stop_Price": row_["Hard_Stop_Price"], **vals,
    })

  for row in pullbacks:
    t = row["Ticker"]
    try:
      tk = yf.Ticker(t)
      time.sleep(0.15)  # Yahoo rate-limit koruması

      # AŞAMA 2A: Bilanço penceresi ve 4 ayrı çeyrek beat kontrolü
      ed = tk.get_earnings_dates(limit=16)
      if ed is None or ed.empty:
        drop_stats["er_window"] += 1
        er_debug_notes.append(f"{t}(NoData)")
        reject(row, "ER_NoData")
        continue

      ed = ed.copy()
      er_time_map = extract_er_time_map(ed.index)
      ed.index = normalize_ny_dates(ed.index)

      future_er = ed[ed.index >= today_naive].sort_index(ascending=True)
      if future_er.empty:
        drop_stats["er_window"] += 1
        er_debug_notes.append(f"{t}(NoFutureER)")
        reject(row, "ER_NoFuture")
        continue
      next_er = future_er.index[0]
      next_er_str = next_er.strftime("%Y-%m-%d")
      er_time = er_time_map.get(next_er, "TBD")
      next_er_est = pd.to_numeric(
          future_er.iloc[0].get("EPS Estimate", np.nan), errors="coerce"
      )

      # Gerçek NYSE işlem takvimine göre T-N çıkış ve elde tutma süresi (resmi tatiller düşülür)
      planned_exit_bday, hold_trading_days = compute_nyse_exit_and_hold(
          today_naive, next_er, EXIT_BDAYS_BEFORE_ER
      )
      if planned_exit_bday is None:
        drop_stats["er_window"] += 1
        er_debug_notes.append(f"{t}(ER:{next_er_str},NoExitSession)")
        reject(row, "ER_Window", Earnings_Date=next_er_str, Hold_Days=hold_trading_days)
        continue
      exit_str = planned_exit_bday.strftime("%Y-%m-%d")

      if not (4 <= hold_trading_days <= 21):
        drop_stats["er_window"] += 1
        er_debug_notes.append(f"{t}(ER:{next_er_str},Hold:{hold_trading_days}d)")
        reject(row, "ER_Window", Earnings_Date=next_er_str, ER_Time=er_time,
               Hold_Days=hold_trading_days)
        continue

      # En az 35 gün aralıklı gerçek son 4 çeyreği seç (Duplicate date korumalı)
      last_4 = get_distinct_past_4_quarters(ed, today_naive, min_gap_days=35)
      win_info = {"Earnings_Date": next_er_str, "ER_Time": er_time,
                  "Exit_Date": exit_str, "Hold_Days": hold_trading_days}
      if len(last_4) < 4:
        drop_stats["beats_surp"] += 1
        reject(row, "Beats_LessThan4Q", **win_info)
        continue
      beats = int((last_4 > 0).sum())
      avg_surp = round(float(last_4.mean()), 2)
      if beats < min_beats or avg_surp > 200.0:
        drop_stats["beats_surp"] += 1
        reject(row, "Beats_Fail", Beats_4Q=f"{beats}/4", Avg_Surp_pct=avg_surp,
               **win_info)
        continue

      # AŞAMA 2B: Derin temel veri & analist revizyon kontrolü
      time.sleep(0.15)

      # v4.11: yaklaşan bilançonun EPS tahminiyle eşleşen çeyrek satırı (0q/+1q) denetlenir
      eps_cut, eps_chg_pct = evaluate_eps_revision(tk, next_er_est)
      win_info.update(Beats_4Q=f"{beats}/4", Avg_Surp_pct=avg_surp,
                      EPS_0q_Chg_pct=round(eps_chg_pct, 2) if pd.notna(eps_chg_pct) else np.nan)
      if eps_cut:
        drop_stats["eps_cut"] += 1
        reject(row, "EPS_Cut", **win_info)
        continue

      rev_growth_pct, target_upside = fetch_verified_fundamentals(
          tk, row["Price"]
      )
      if rev_growth_pct is None or target_upside is None:
        drop_stats["fund_missing"] += 1
        reject(row, "Fund_DataMissing", Rev_Growth_pct=rev_growth_pct,
               Target_Upside_pct=target_upside, **win_info)
        continue
      if rev_growth_pct <= 0.0 or target_upside < 5.0:
        drop_stats["fund_target"] += 1
        reject(row, "Fund_Threshold", Rev_Growth_pct=rev_growth_pct,
               Target_Upside_pct=target_upside, **win_info)
        continue

      analyst_mod, analyst_note = evaluate_analyst_21d(
          tk, today_naive, row["Price"], target_upside
      )

      bw_overlap = [
          f"{bw}({dt_bw.strftime('%m/%d')})"
          for bw, dt_bw in bw_dates.items()
          if today_naive <= dt_bw <= planned_exit_bday and bw != t
      ]

      row["EPS_0q_Chg_%"] = win_info["EPS_0q_Chg_pct"]
      row["Rev_Growth_%"] = rev_growth_pct
      row["Target_Upside_%"] = target_upside
      row["Analyst_21D"] = analyst_note
      row["Earnings_Date"] = next_er_str
      row["ER_Time"] = er_time
      row["Hold_Days"] = hold_trading_days
      row["Exit_Date"] = exit_str
      if bw_overlap:
        row["BW_Overlap"] = ", ".join(bw_overlap[:3])
      elif bw_missing:
        row["BW_Overlap"] = f"Unverified(no data: {'/'.join(bw_missing)})"
      else:
        row["BW_Overlap"] = "Clear"
      row["Beats_4Q"] = f"{beats}/4"
      row["Avg_Surp_%"] = avg_surp

      p1, p2, p3, total_70 = compute_setup_score_breakdown(row, analyst_mod)
      row["P1_Tech_32"] = p1
      row["P2_SecFlow_30"] = p2
      row["P3_Fund_8"] = p3
      row["Analyst_Mod"] = analyst_mod
      row["Setup_Score_70"] = total_70
      row.update(data_warning(row))

      candidates.append(row)
    except Exception as e:
      drop_stats["api_err"] += 1
      reject(row, f"API_Error({type(e).__name__})")
      continue

  print(
      "      Filter Breakdown -> ER Window:"
      f" -{drop_stats['er_window']} | Beats/Surp: -{drop_stats['beats_surp']} |"
      f" EPS Cut: -{drop_stats['eps_cut']} | Growth/Target:"
      f" -{drop_stats['fund_target']} (data missing: -{drop_stats['fund_missing']}) |"
      f" API Err: -{drop_stats['api_err']}"
  )
  if rejects:
    rej_file = f"rejects_{SCANNER_VERSION.replace('.', '_')}_{today_str}.csv"
    pd.DataFrame(rejects).to_csv(rej_file, index=False)
    print(f"      [i] {len(rejects)} elenen aday sebepleriyle {rej_file} dosyasına yazıldı.")
  if er_debug_notes:
    print(f"      [i] ER Window Drops: {', '.join(er_debug_notes)}")

  res_df = pd.DataFrame(candidates)
  if not res_df.empty:
    res_df = res_df.sort_values(
        by=["Setup_Score_70", "Hold_Days"], ascending=[False, True]
    )
    filename = (
        f"candidates_{SCANNER_VERSION.replace('.', '_')}_{today_str}.csv"
    )
    res_df.to_csv(filename, index=False)
    print(
        f"[3/3] Saved {len(res_df)} institutional-grade setups to {filename}\n"
    )
    display_cols = [
        "Ticker",
        "Sub_ETF",
        "Price",
        "10D_Ret_%",
        "RSI_14",
        "Inst_Footprint",
        "Trigger_Status",
        "ER_Time",
        "Hold_Days",
        "Exit_Date",
        "BW_Overlap",
        "Hard_Stop_Price",
        "Risk_%",
        "Analyst_21D",
        "Setup_Score_70",
    ]
    print(res_df[display_cols].to_string(index=False))
    if not market_regime.startswith("GREEN"):
      print(
          f"\n[i] Macro Regime: {market_regime} — bilgi amaçlı, filtre/puana dahil"
          " değil. (2016-26 testi: RED dönem sinyalleri mutlak getiride zayıf değil,"
          " ama dalgalanma ve boşluk (gap) riski daha yüksek.)"
      )
  else:
    print(
        f"\nNo candidates passed the {SCANNER_VERSION} filters today (Macro"
        f" Regime: {market_regime})."
    )
  print_stale_warning(stale, n_checked, expected_session)


if __name__ == "__main__":
  run_scanner()

# scanner v4.11 - Latest:
#   - Data freshness check: warns in the terminal and adds a Data_Warning column to the CSVs
#     when Yahoo has not delivered the last completed NYSE session (scan is not stopped).
#   - Exit timing & NYSE calendar: default exit moved from T-3 to T-2 real NYSE trading
#     sessions before Earnings_Date (captures peak T-2 drift; skips official NYSE holidays).
#     Also extracts ER_Time (BMO / AMC / TBD) from Yahoo's timestamp.
#   - Stage-1 trend & volatility floor: requires a rising 200-SMA (SMA200 > SMA200_20d_ago)
#     and a volatility-adjusted pullback floor ((20D_High - Close) >= 2.0 * ATR14).
#   - De-noised Setup_Score_70: Beats_4Q, Avg_Surp_% and Rev_Growth_% stay strictly as
#     Stage-2 binary gates and carry 0 ranking points; P1_Tech_32 (16/11/6 x2) +
#     P2_SecFlow_30 (15/10/5 + 15/5) + P3_Fund_8 (Target_Upside 8/5/2) + Analyst_Mod.
#   - Matched-quarter EPS-cut check: matches next_er's EPS estimate against 0q/+1q in
#     eps_trend so staggered fiscal calendars are never audited on the wrong quarter.
#   - Risk & robustness: caps Pos_%_per_1%_Risk at 25.0%, replaces private yf.shared._ERRORS
#     dependency with public DataFrame checks, and supports TICKER[,SUB_ETF] in custom_tickers.txt.
