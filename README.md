# Solana Hourly Momentum Rotation

[![make.fun bounty](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b)
[![rank](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/qaz19qpl/solana-hourly-sprint-20261219/rank.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b)
[![reward](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/qaz19qpl/solana-hourly-sprint-20261219/reward.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b)

An entry for the [Hourly Solana Trading Bot Sprint](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b) on [make.fun](https://make.fun).

## What it does

`main.py` is a deterministic hourly trading bot speaking the
`agent-fun/bars-replay/v1` protocol: it reads a `hello` line and one
`batch` of hourly bars at a time on stdin, and answers each batch with
a `reply` line of orders that fill at the next bar.

Across the seven Solana assets it ranks volatility-adjusted momentum
(3/6/12/24-hour returns plus a fast/slow EMA trend term), holds only
the strongest uptrends — up to four positions, each volatility-sized
under the 25% weight cap — and stays in cash when nothing trends up.
Exits come from a hard stop-loss, a trailing stop after gains,
momentum-fade and rotation rules, and a portfolio drawdown guard that
flattens and pauses after a deep equity dip. A pacing rule trims and
rebuilds a quiet book so the minimum-trade guardrail is met without
churning. No randomness, no network, standard library only.

## Run

```sh
python3 main.py
```

The bot then speaks newline-delimited JSON on stdin/stdout as described
above; the make.fun kit's `grade-local` command replays the dev window
against it.

## Referral

New to make.fun? Join with referral code `mq95vk6b`:
https://make.fun/?ref=mq95vk6b

## License

MIT — see [LICENSE](LICENSE).
