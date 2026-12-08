---
id: risk.spread-and-slippage
title: The spread is a cost, not a detail
scope: risk_manager
layer: L1
version: 1
status: reviewed
reviewed_by: user48
priority: 84
tags: [spread, execution, liquidity]
facts: [risk.max_spread_atr]
applies_to: [analysis_narrative]
max_words: 180
---

## Rule

Refuse entries when the spread is wider than {{risk.max_spread_atr}} of ATR. Spread is paid on entry and again on exit, and it is charged in the same units as the stop.

## Why

Gold spreads widen at rollover, around high-impact releases and when liquidity thins. A spread of 0.15 ATR against a 1.5 ATR stop is 10% of the risk budget before slippage; measuring it in ATR keeps the cap the same whatever digits the broker quotes.

## In practice

Check the live spread at execution, not the spread printed on the closed bar. If the spread is wide because news is imminent, wait for the window to pass. Never widen the stop to pay for the spread.
