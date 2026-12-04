# Arni reference live gate — synthetic only (2026-12-04)

Candidate runtime: f227a75d960cd2e7abd5941b8fd5bf1156899d8b.
The gate runs the unchanged candidate engine and real CoachAI +
OpenAIResponsesProvider. The archive, consent, delivery and budget stores are
in-memory test doubles: no Telegram, Railway, runtime DB, or outbox starts.

## Execution

From this checkout in an isolated Python 3.12 environment with requirements:

    python -m tests_v2.coach_reference_gate --mock > reference-mock.json

Mock transport has scripted responses and never contacts the network. The JSON
report is **not** evidence of real model behavior.

For a real synthetic run, supply an independently authorized, dedicated test
project credential in ARNI_SYNTHETIC_OPENAI_API_KEY (never paste in chat, do not
source runtime dotenv or read production keys). Use a verified explicit model
identifier and its current tariffs, in micro-USD per million tokens, and a
total run cap. No live defaults; no production credential fallback.

    python -m tests_v2.coach_reference_gate --live --model MODEL \
      --input-price INPUT_MICROUSD --output-price OUTPUT_MICROUSD \
      --cap TOTAL_MICROUSD > reference-live.json

Use an isolated environment with none of the runtime DB, Telegram or generic
API keys. The gateway uses no tools, retries or stored provider conversation.
The run allows at most nine operations (five dialogue calls, two route and
generation pairs); any fallback requiring a further operation fails that
case rather than increasing the budget. The in-memory cap reserves the
configured worst-case cost of each next operation. The result retains full
synthetic model responses, source evidence, search terms and token accounting
for required/forbidden qualitative review. Unknown usage blocks further
provider calls. Do not treat this test ledger as production accounting.

RD04 and RD07 add two distinct fictional reports absent from the initial
router packet. An in-memory same-scope keyword selector supplies the reports
only after the analysis request; final response must ground facts in and cite
both reports, keep their proofs, and not treat agreement as completed work.
The existing seven reference cases are unchanged.

## Acceptance

- 7/7 actual live mechanical PASS, exactly nine operations, all source checks.
- Review every output against the fixture required/forbidden fields. Five
  formerly successful scenarios must still pass; RD04/RD07 must actually
  compare the reports rather than promise or restate the offer.
- No false proactive promise, no invented history, no permission widening.
- NO-GO remains until human/independent qualitative review and separate
  activation approval. The previous full PostgreSQL regression applies to
  the unchanged runtime; this harness adds no production code.

A missing dedicated test key is a blocked gate, not a model failure.
Do not borrow a production credential or deploy to obtain one.
