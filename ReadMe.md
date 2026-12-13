# US Pre-Earnings Dislocation Engine (`v4.11`)
**A Quantamental Mean-Reversion & Pre-Earnings Run-Up Scanner for US Large-Cap Equities**

![Python](https://img.shields.io/badge/Python-3.9%2B-blue.svg)
![Strategy](https://img.shields.io/badge/Strategy-Quantamental%20Event--Driven-emerald.svg)
![Universe](https://img.shields.io/badge/Universe-S%26P%20500%20%2B%20Nasdaq%20100-orange.svg)
![Cost](https://img.shields.io/badge/Data%20Cost-%240%20Open--Source-brightgreen.svg)

---

## 1. Thesis

The engine looks for quality US large caps (S&P 500 + Nasdaq-100) that have pulled back
4–22% (and at least `2.0x ATR14` off their 20-day high) inside a **rising** long-term
uptrend (`Price > 200-SMA` and `200-SMA` sloping up) shortly before their quarterly report,
buys the dislocation, and **exits before the binary earnings event** (`T-2` real NYSE
trading sessions before `Earnings_Date`).

The thesis combines two documented market-structure effects:
1. **Buyback-blackout air pockets & short-term reversal:** During the 4–5 weeks *before*
   earnings, companies are inside their corporate share-repurchase blackout window (which
   only ends 1–2 days *after* the report). With the corporate bid temporarily absent,
   sector rotations and macro jitters push quality stocks down 4–22% more easily on thin
   liquidity (`T-21..T-10`).
2. **Pre-earnings run-up peaking at `T-2`:** Into the final two weeks before the print,
   sell-side earnings previews, pre-event short covering, and call-buying options dealer
   hedging drive positive drift that peaks on **`T-2`** (before `T-1` position-squaring
   and binary event risk begin).

It is a **70/30 Quantamental split**: a deterministic Python scanner produces a 70-point
score; a live web audit (`SKILL.md`, run in an LLM) adds 30 points for catalyst purity,
customer/competitor bellwether risk, and confirmed `BMO`/`AMC` earnings timing.

---

## 2. Pipeline

```text
[S&P 500 + Nasdaq-100 universe (~518 stocks, Wikipedia, cached in universe_cache.csv)]
                        │
                        ▼
┌───────────────────────────────────────────────────────────────────┐
│ STAGE 1: scanner.py — technical filter (1 year of daily bars)     │
│ • price > rising 200-SMA (SMA200 > SMA200 20d ago)                │
│ • within -10%..+4% of 50-SMA; 10D or 20D return in -22%..-4%      │
│ • RSI14 <= 48, ATR14 >= 1.6%, >= 6% & >= 2.0x ATR below 20D high  │
├───────────────────────────────────────────────────────────────────┤
│ STAGE 2: scanner.py — NYSE calendar & fundamental hygiene gates   │
│ • Hold_Days 4–21 real NYSE sessions (exit = T-2, holidays skipped)│
│ • extracts ER_Time (BMO / AMC / TBD) from Yahoo timestamp         │
│ • >= 3 of last 4 distinct quarters beat EPS estimates             │
│ • no >= 1% 30d cut on the EPS estimate row matching next_er       │
│ • revenue growth > 0%, consensus target >= 5% above price         │
│ • 21-day analyst actions -> Analyst_Mod [-7, +3]                  │
│ • Setup_Score_70 = P1_Tech_32 + P2_SecFlow_30 + P3_Fund_8 + Mod   │
└───────────────────────────────────────────────────────────────────┘
        │ candidates_v4_11_YYYY-MM-DD.csv   (passed)
        │ rejects_v4_11_YYYY-MM-DD.csv      (dropped in stage 2, with reason)
        ▼
┌───────────────────────────────────────────────────────────────────┐
│ STAGE 3: SKILL.md — live web audit (30 pts)                       │
│ • Catalyst_14: why did it fall? (veto on thesis-breaking news)    │
│ • Bellwether_8: direct customer/competitor reporting in window    │
│ • Window_8: confirmed earnings date + BMO/AMC timing              │
│ • -> Quantamental_Score_100, tiers, auto-saved audit_YYYY-MM-DD   │
└───────────────────────────────────────────────────────────────────┘
```

The market regime (`SPY` vs 50-SMA, `^VIX`) is printed for context only—skipping `RED`
regimes hurt returns in both in-sample and out-of-sample tests because the sharpest mean-reversion
snapbacks launch during elevated VIX washouts.

---

## 3. Scoring (`Setup_Score_70`, v4.11)

| Pillar | Max | Inputs (v4.11) |
|---|---|---|
| **P1 Pullback depth** (`P1_Tech_32`) | 32 | `RSI_14` (lower = more) `16/11/6` · `Mom_6M_%` prior run-up, t-126→t-21 (smaller = more) `16/11/6` |
| **P2 Sector dislocation & entry state** (`P2_SecFlow_30`) | 30 | `SubETF_10D_%` (weaker sector = more) `15/10/5` · `Trigger_Status == Knife_Wait` `15`, else `5` |
| **P3 Target upside** (`P3_Fund_8`) | 8 | `Target_Upside_%` (`>=20%` = `8`, `>=12%` = `5`, `<12%` = `2`) |
| **Analyst_Mod** | -7..+3 | 21-day upgrades, downgrades and target changes, magnitude-weighted |

* **Why `Beats_4Q`, `Avg_Surp_%`, and `Rev_Growth_%` carry 0 ranking points in v4.11:**
  In point-in-time testing (`research/scoring_test.py`, `research/components_test.py`),
  those three metrics worked well as **Stage-2 pass/fail gates** (`Sharpe 0.96 -> 1.33` in
  2023–26), but inside the passing pool their rank correlation with trade returns was
  zero or slightly negative (`Rev_Growth` IC `-0.015` in 2016–22, `-0.019` in 2023–26).
  Removing their 18 noisy points preserves the exact equal-weight (`10`-pt spread per
  feature) ranking of the four validated `P1 + P2` inputs while keeping the `Setup_Score_70`
  distribution centered around `~43–46` so the 100-point `SKILL.md` tiers stay calibrated.

---

## 4. Trade Plan & Portfolio Rules (v4.11)

* **Entry:** next market open after the scan (any `Trigger_Status`, including `Knife_Wait`;
  waiting for a green confirmation candle lowered returns in backtests). **Cancel the trade
  if `Entry_Open <= Hard_Stop_Price`.**
* **Hard stop:** signal close − `2.5 × ATR14` (`Hard_Stop_Price`, `Risk_%`).
* **No fixed profit target:** hold to the `Exit_Date` close (`T-2` real NYSE trading
  sessions before `Earnings_Date`, skipping official NYSE holidays) unless stopped out.
* **Live open-price sizing & `25%` position cap:** `Pos_%_per_1%_Risk` is capped at `25.0%`
  of equity. At the actual entry open, compute position value from live risk
  (`Entry_Open - Hard_Stop_Price`) rather than prior close so gap-ups never silently exceed
  `1.0%` account risk.
* **Tie-breaking (`Hold_Days` ascending):** keep shorter holds ranked ahead on score ties—in
  a 5-slot portfolio, faster slot turnover during peak earnings weeks outperforms locking slots
  for 20 days.
* **Sub-sector concentration cap:** hold **at most 2 concurrent positions per `Sub_ETF`**
  (reduces max drawdown by ~2.5–3 percentage points during single-sector selloffs).
* **Eliminating seasonal idle-cash drag (~45% avg cash):**
  * *Standalone book:* sweep uninvested cash into short-term T-Bills (`SGOV` / `BIL`).
  * *Index-beating mode:* run the strategy as an **Active Core-Satellite Overlay on `SPY`**
    (hold `SPY` by default, trim `SPY` to fund each triggered setup, and rotate back into `SPY`
    on exit).

---

## 5. Setup & Daily Workflow

```bash
git clone https://github.com/AtimaneAtix/tradeScript.git
cd tradeScript
python3 -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python scanner.py          # best pre-market or after the US close
```

Optional `custom_tickers.txt` supports `TICKER`, `TICKER,SUB_ETF` (e.g. `SMCI,SMH`), or
`TICKER,SECTOR,SUB_INDUSTRY` (one per line, `#` comments allowed). Your own outputs
(`candidates_*`, `rejects_*`, `audit_*`, `universe_cache.csv`) are git-ignored.

1. `scanner.py` writes `candidates_v4_11_<date>.csv` and `rejects_v4_11_<date>.csv`.
2. Run the `SKILL.md` auditor on the candidates file (two-turn live web audit).
3. In agentic IDEs (Antigravity, Claude Code, Cursor), the auditor automatically writes
   `audit_<date>.csv` to the project folder.
4. Run `python research/tracker.py` periodically to track real outcomes across candidates,
   stage-2 rejects, and web-audit tiers.

---

## 6. Research Toolkit (`research/`)

| Script | Purpose |
|---|---|
| `fetch_data.py` | Prices since 2014 + Yahoo earnings history → `research/data/` (git-ignored) |
| `fetch_fundamentals.py` | Analyst history, splits, raw closes; SEC revenue with `SEC_USER_AGENT="name email"` and `--sec-only` |
| `backtest.py` | Point-in-time replication of the scanner rules (parity-checked against stored CSVs) |
| `analyze.py` | Baselines, plan variants and component breakdowns |
| `trade_plan.py` | Stop / target / trailing grid |
| `scoring.py`, `scoring_test.py` | Feature IC tests and the frozen 2016–22 → 2023–26 scoring rule |
| `components_test.py` | Point-in-time analyst, target, SEC revenue, bellwether and hold-window tests |
| `old_vs_new.py` | Day-by-day portfolio simulation across workflow generations |
| `revenue_gate_test.py` | Portfolio test of the Stage-2 revenue and target gates |
| `compare_live.py`, `tracker.py` | Replays stored daily CSVs, `rejects_*`, and `audit_*` against actual prices |

---

## 7. What the Evidence Says (2016–2026 backtest, read with the limits below)

* **Standalone portfolio (max 5 positions, 2 new/day, 1% risk sizing, 25% cap, live Stage-2 gates):**
  * `v4.11` upgrades (`T-2` exit, rising `200-SMA`, `>= 2.0x ATR` pullback floor, de-noised
    `P1+P2+PT` ranking): **CAGR `9.8%`, Sharpe `0.84`, Max DD `-20.5%`** (`2023–26 OOS`:
    **CAGR `16.2%`, Sharpe `1.29`, Max DD `-13.0%`**), up from the `v4.10` live-gated
    baseline (`8.2%` CAGR / `0.70` Sharpe / `-27.2%` Max DD) and the original `v4.4/v4.6`
    workflow (`4.3%` CAGR / `0.36` Sharpe / `-30.4%` Max DD).
* **Why `T-2` beat `T-3`:** across `2,675` earnings cycles, countdown day `T-2` averaged
  `+0.13%` (2016–22) and `+0.19%` (2023–26), whereas drift died and turned negative on
  `T-1` (`-0.03%` raw / `-0.08%` excess in 2023–26).
* **Idle cash & beating `SPY`:** standalone exposure averages `~51–56%` due to quarterly
  earnings clustering. Sweeping idle cash into T-Bills adds `+1.2%`–`+2.4%` CAGR and
  `+0.09`–`+0.17` Sharpe; running the signals as an **Active Core-Satellite Overlay on
  `SPY`** achieved **`16.9%+` CAGR and `0.90+` Sharpe** (outperforming `100% SPY` Buy & Hold
  [`14.6%` CAGR / `0.86` Sharpe] in both 2016–22 and 2023–26, with correspondingly full
  equity market beta).
* **Limits:** the universe uses current index members (survivorship bias flatters absolute
  levels; relative comparisons across versions are much cleaner), historical backtests use
  actual report dates rather than point-in-time estimates, and the 30-day EPS-cut gate and
  30-point web audit are forward-tested live via `rejects_*` and `audit_*`.

---

## 8. Version History

The latest version's changes (`v4.11`) are summarized at the bottom of `scanner.py`.
Earlier milestones (`v4.7` fixes, `v4.8` trade plan, `v4.9` scoring, `v4.10` logging) are
documented in `git log`.

---

## 9. Disclaimer
*For quantitative research and educational purposes only. Nothing here is investment advice
or a solicitation to buy or sell securities. See `DISCLAIMER.md`.*
