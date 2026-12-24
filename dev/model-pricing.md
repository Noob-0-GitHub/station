# Model pricing coverage

Checked on 2026-11-03 against OpenAI's current pricing and individual model pages. This is a developer accounting note, not a claim about subscription capacity or actual per-request subscription cash charges.

## Canonical model IDs and Standard rates

All figures are USD per million tokens, in input / cached-input / output order:

- `gpt-6-astra`: 10 / 1 / 50.[1][2]
- `gpt-6-luna`: 0.10 / 0.01 / 0.50.[1][3]
- `gpt-6.1-terra`: 1 / 0.05 / 5.[1][4]

These are the exact currently documented IDs, not guessed `gpt-6.1-astra`, `gpt-6.1-luna` or `gpt-6-terra` aliases. No unlisted snapshot or alias is added.

Each model's page says that prompts with **more than 272,000 input tokens** use 2x input/cache rates and 1.5x output rates for the **whole request**.[2][3][4] The threshold counts fresh plus cached input; exactly 272,000 tokens remains Standard short-context pricing. The existing `credits.call_cost` implementation already supports this rule, so this change adds price rows without changing the pricing engine.

Only Standard-equivalent token prices are covered here. OpenAI lists separate Batch/Flex, Fast and other processing prices; this change does not add speed-tier detection, regional premiums or built-in tool fees.[1]

## Codex accounting path

`Codex.call` subtracts cached tokens from total input to produce fresh input, reports cache reads separately, and currently reports zero cache-creation tokens. `Life.record_usage` looks up the actual responding route's model, computes list USD, and multiplies by the provider's configured factor. The same price rows are also available to `station api`'s OpenAI token-usage accounting.

(Factor updated on 2026-12-21; see "Subscription factors" below.) The production Codex factor was already configured to `20/245` under Anthony's USD-normalized budget convention. It remains a subscription-budget assumption, not an OpenAI capacity guarantee. This change does not change provider factors, daily/weekly budgets, selected models, fallbacks, authentication or existing ledger rows.

OpenAI's pricing page lists cache writes with 30-minute and 12-hour retention.[1] Do not encode those as Anthropic's existing `cache_write_5m` / `cache_write_1h` fields. No OpenAI cache-write price is claimed to have been accounted for by the current Codex usage path. If that usage shape changes, add retention-aware accounting and tests rather than charging a guessed retention rate.

## Configuration and production synchronization

The new rows live in `station/config.py` defaults and are merged with local `station.yaml`. Existing local overrides win. Production can inherit these rows through the ordinary code hot reload; no local YAML edit is required if those model names are not overridden.

Source changes and production deployment are separate operations. Synchronize only the reviewed commit after the production approval gate, observe a successful `reload_check`, verify effective prices in a fresh interpreter, and verify that sleep, routing, budget/factors and old ledger entries remain unchanged. Do not wake the AI or spend a live-model probe just to test accounting.

Unknown/unconfigured models remain a separate open issue: the existing model-loop path can record `list_usd=null` with zero credits. Adding these three exact rows does not make pricing complete for every OpenAI model or fix that fail-open behavior.

## Verification

`tests/test_codex_model_pricing.py`: **25 new offline cases passed**, with sockets blocked and a separate network namespace. Coverage includes:

- Exact rates and long-context settings for all three models.
- Short context, exactly-at-threshold, above-threshold, and cached-input-only threshold crossing.
- Codex usage normalization through actual ledger recording, including the configured Codex factor, zero subscription per-call paid USD and token totals.
- OpenAI API token accounting with the same Standard model base rates.
- Local configuration merging without changing the selected model, fallback or budget/factors.

Previously passing tests were not rerun. No real model, credential refresh, provider charge or production mutation was used by these tests.

## Sources

[1] https://developers.openai.com/api/docs/pricing — OpenAI API pricing
[2] https://developers.openai.com/api/docs/models/gpt-6-astra.md
[3] https://developers.openai.com/api/docs/models/gpt-6-luna.md
[4] https://developers.openai.com/api/docs/models/gpt-6.1-terra.md

## Image generation

Checked on 2026-11-04 against the `gpt-image-2.5-flare` model page. Standard rates, USD per million tokens: text input 5 (cached 1.25), image input 8 (cached 2), image output 30. Text output is not billed. Snapshot `gpt-image-2.5-flare-2026-09-08` maps to the base name.

`api.openai_cost` prices image-model usage by token kind when `input_tokens_details.image_tokens` is present: text input at `input`, image input at `image_input`, cached image input at `image_cache_read` when `cached_tokens_details.image_tokens` is reported (otherwise cached tokens count as cached text), and `output_tokens` at `output`. A model without an `image_input` rate stays unpriced instead of charging image tokens as text. Existing ledger rows are not recalculated.

## December additions

Checked on 2026-12-21 against the individual model pages. Standard rates, USD per million tokens, input / cached input / output:

- `gpt-4.1-mini`: 0.40 / 0.10 / 1.60.
- `gpt-5.4-mini`: 0.75 / 0.075 / 4.50.
- `gpt-5.4-nano`: 0.20 / 0.02 / 1.25.
- `gpt-5.5` and `gpt-5.6-sol`: 5 / 0.50 / 30; above 272,000 input tokens the whole request costs 2x input and 1.5x output.
- `claude-opus-5-6`: 4 / 0.20 / 20, 5-minute write 5, 1-hour write 8 (same as Opus 5.5).

The Opus 5.5 cached-input default was 0.40 and is corrected to 0.20. Past Opus 5.5 rows used the CLI's own list price and were not affected. The CLI did not report a list price for Opus 5.6 on its first day, so those calls were recorded unpriced.

`gpt-5.6-sol` also charges for cache writes (1.25x or 2.5x input by lifetime); `api.openai_cost` still bills them as plain input. Existing ledger rows are not recalculated.

Sources: https://developers.openai.com/api/docs/models/<model> and https://platform.claude.com/docs/en/models/opus-5-6/overview

- `gemini-4-neon`: 3 / 0.15 / 15 and `gemini-4-hydrogen`: 1.50 / 0.075 / 7.50, for every agy effort suffix. Source: https://ai.google.dev/gemini-api/docs/pricing

## P0 decision, 2026-12-23 (implemented; rates are deployment configuration)

Use normal rates only. No promotion multiplier, including the Claude holiday offer. Divide 20 by the following monthly API USD equivalents at full precision. Apply the actual provider/model pair to both resident and judge calls; store the applied factor. No historical repricing, quota changes or changes to AGY's record-only status.

- Codex Plus: default 354 (Wokey mixed); GPT-6.3 Astra 435 (local estimate above ModelDial's pre-change 428.13); 6.2 Sol 228.80; 6.1 Sol and Terra 202.80 each. Sol estimates predate shared limits; Terra is extrapolated, not measured. Do not apply Pro results to Plus.
- Claude Pro: default 925 (Wokey mixed); Opus 5.6 838.24 and Sonnet 5.6 630.39 (ModelDial extrapolations from Max, not direct Pro measurements).
- AGY: default, Neon, Hydrogen and Helium 526 each (Wokey for Neon/Hydrogen; provisional for Helium). Match known effort suffixes. A factor does not supply a missing API price.
- Direct OpenAI API and Tavily: 1.0.

Use [ModelDial Codex](https://modeldial.com/subscriptions/codex) and [Claude](https://modeldial.com/subscriptions/claude) alongside Wokey below. [Artificial Analysis](https://artificialanalysis.ai/) task costs are not subscription quotas.

## Subscription factors (2026-12-21 baseline)

Set on 2026-12-21. Factor = monthly fee / API list value of a fully used month (weekly value x 4.35). These are estimates, not provider guarantees.

- Codex Plus: 20/435, about $100 a week. Own check on one account, 2026-12-19 to 12-21, almost all GPT-6.3 Astra at its own rates: $86-112 a week. Some calls are uncertain because of an account rotation on 12-20. Wokey: $82 a week (407 accounts, middle half $66-96). The first value set that day, 20/354, came from Wokey; its own check mixed two accounts and is withdrawn.
- Claude Pro: 20/925. Wokey: $213 a week (32 accounts, middle half $191-226). Own check: $73-81 against 34%, or about $190-196 a week after halving Opus 5.6 for the holiday offer that ends 2027-01-03. The offer is not in the factor.
- Google AI Pro through agy, Neon and Hydrogen: 20/526. Wokey: $121 a week (middle half $112-127). Own check: $26.63 against 23 points, about $116 a week.

The own checks miss any use outside this server; Claude was also used elsewhere, so its figure is a lower bound. Wokey's Codex estimate moved from $137 to $82 in one week, so recheck it first. Carbon is reported to use the agy quota at 3x list price and partner models have a separate pool; both stay unpriced instead of using `factor.agy`.

Sources: https://wokey.ai/codex-usage-limits, https://wokey.ai/claude-usage-limits, https://wokey.ai/antigravity-limits
