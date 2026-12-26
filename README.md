<div align="center">
<img src="mingshai/static/icon.svg" width="84" alt="Suo Yi Ran icon">

# Natural-Language Stock Screener

**Turn an investment idea into editable criteria and inspect the evidence behind each result.**

[Live demo](https://mingshai-production.up.railway.app) · [How it works](#how-it-works) · [Run locally](#run-locally) · [简体中文](README.zh-CN.md)

![Python](https://img.shields.io/badge/Python-3.11%2B-1E2761?style=flat-square)
![FastAPI](https://img.shields.io/badge/FastAPI-1E2761?style=flat-square)
</div>

Suo Yi Ran (所以然) helps users explore Chinese A-share stocks using a natural-language idea. It turns that idea into a reviewable condition table, applies the confirmed conditions with a deterministic engine, and shows why each stock passed, failed or could not be evaluated. The app and most supporting documentation are currently in Chinese. The project is an analytical tool, not a prediction or trading recommendation.

<p align="center"><img src="docs/images/v0.2.1/results.jpg" alt="Screening results and evidence" width="100%"></p>

<sub>Screenshot from the deployed 0.2.1 application on October 25, 2026; see the [capture record](docs/images/v0.2.1/README.md). The screenshot uses rule-based parsing and displays data timestamps.</sub>

## How it works

1. **Describe an idea.** Natural language is mapped to supported concepts and metrics. An optional language model can draft criteria; rule-based parsing is used when the model is unavailable.
2. **Clarify and edit.** Review ambiguous terms, assumptions, thresholds and benchmarks. Unsupported or unresolved intent stops execution instead of being silently discarded: the words that were not understood are quoted back, and a one-character slip or a side remark can be fixed or removed with one click.
3. **Screen deterministically.** The engine applies the conditions to a qualified snapshot. Missing data is reported separately, not treated as a pass.
4. **Inspect evidence.** Review the funnel, near misses, excluded stocks, condition sensitivity and evidence cards with fields, periods, timestamps and request IDs where available.

The model does not select stocks or calculate results. It may translate the request, with every item checked against the rule-based parse, and select verified fact identifiers for explanations; displayed values and units are supplied by the program. The same strategy and snapshot produce the same run identifier.

<table><tr><td width="50%"><img src="docs/images/v0.2.1/conditions.jpg" alt="Editable conditions"></td><td width="50%"><img src="docs/images/v0.2.1/evidence.jpg" alt="Evidence card"></td></tr></table>

## Features and boundaries

- Edit criteria, compare absolute values with industry or market medians, and review missing-data and conflict warnings.
- Explore the effect of removing conditions or adjusting thresholds; compare stocks, save strategies, monitor changes and export CSV.
- Use a synthetic demo without provider credentials. Live screening requires a qualified Tonghuashun Financial Data (Fuyao) snapshot and API access.
- Failed data builds or quality checks do not replace a previously qualified snapshot; fallback and data timestamps are shown.
- OR, nested logic, unsupported periods and some historical conditions are not executed. Unresolved intent must be corrected before screening.
- Historical valuation snapshots are unavailable in the current data pipeline, so the project does not offer historical backtests for valuation criteria. Large/mid/small-cap groups use CSI 300/500/1000 membership as proxies rather than market capitalization.
- A cap such as “P/E below 15” also matches loss-making companies, because their P/E is negative. The app counts them and offers a one-click “above 0” condition. Suspended stocks are labeled, not removed.

## How well it reads a sentence

Each test query has one acceptable outcome: run with exactly the conditions the user stated, or stop for the right reason. A query that runs with the wrong meaning is the worst result and is counted separately.

| Blind set, first scoring | Queries | Correct in 0.2.1 | Correct now | Ran with the wrong meaning |
|---|---:|---:|---:|---|
| 1 | 130 | 45 (34.6%) | 98 (75.4%) | 3 before, 0 now |
| 2 | 100 | 28 (28.0%) | 76 (76.0%) | 4 before, 0 now |
| 3 | 129 | 39 (30.2%) | 102 (79.1%) | 5 before, 0 now |
| 4 | 126 | 79 (62.7%) | 100 (79.4%) | 0 before, 0 now |

These figures are for the rule-based parser, frozen before each set was written. The queries were written and labeled by separate LLM sessions that had not seen the parser, not by real users, so read them as a check on the parser rather than a measure of user satisfaction. Set 4 was written in the voices of more than 70 made-up users who do not know what the app supports, so 100 of its 126 queries should be stopped; of the 26 that should run, the parser ran 10 (3 in 0.2.1). The remaining misses are mostly queries that could have run but were stopped, often because of small talk in the sentence. Reviews that search for failures on purpose still find sentences that run with the wrong meaning; each one is fixed as a class and added to the regression set. See [evaluation notes](eval/README.md).

## Run locally

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/). The following starts the synthetic demo without keys:

```bash
git clone https://github.com/flukier1016/nl-stock-screener.git
cd nl-stock-screener
uv venv --python 3.12
uv pip install -e ".[dev]"
MINGSHAI_DATA=demo uv run uvicorn mingshai.app:app --port 5577
```

Open `http://localhost:5577`. Demo stock names identify the data as synthetic. For live data, copy `.env.example` to `.env`, configure your Fuyao key securely, and build a snapshot before starting:

```bash
cp .env.example .env
uv run --env-file .env python -m mingshai.data.build --limit 200
uv run --env-file .env uvicorn mingshai.app:app --port 5577
```

The `--limit 200` build is for integration checks; omit the limit for a full snapshot. An LLM key is optional. See [`.env.example`](.env.example) and the [runbook](docs/RUNBOOK.md) for credentials, automatic updates, budget controls and recovery. Never commit keys or local snapshots.

## Data and methodology

The live pipeline uses Fuyao APIs for A-share metadata, industry and index membership, valuation snapshots, financial statements, prices, corporate actions and the trading calendar. It records source fields, reporting periods and request IDs for provenance. A new snapshot replaces the old one only if every source (valuations, latest prices, price history, turnover, financial indicators and income statements) covers at least 85% of stocks and at least 30% of stocks paid a cash dividend in the past year; otherwise the last qualified snapshot stays in use.

Some definitions are deliberate proxies or approximations: growth rates are calculated from reported income-statement values, industry comparisons require sufficient valid peers, and dividend yield uses cash dividends over the preceding 365 days, restated to today's share count after bonus and rights issues, divided by the latest close. Values are compared at six decimals, so a stock exactly at a threshold is judged by the operator the user chose. Reporting-period and freshness limitations appear in the application. See the [Chinese data methodology](README.zh-CN.md#数据与口径) for the full definitions.

## Tests and documentation

```bash
uv run pytest
uv run python eval/check_acceptance.py
uv run python eval/check_intent.py
```

The suite covers the screening path, whole-sentence intent, data contracts, fallbacks and evidence binding; live model and provider tests require separate credentials. See [testing](docs/TESTING.md), [AI usage](docs/AI_USAGE.md), [evaluation](eval/README.md), [product decisions](docs/PRODUCT_DECISIONS.md) and [runbook](docs/RUNBOOK.md). These references are currently in Chinese.

## License and use

Project code is licensed under [MIT](LICENSE). Third-party data and provider content remain subject to their own rights and terms. The application filters and explains data based on user-defined criteria; it does not predict returns or offer buy/sell advice.
