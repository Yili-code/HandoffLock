# Policy extraction evaluation

The fixture contains 32 manually authored reference cases in English and Traditional Chinese. Review the source sentence, gold rules and notes together before freezing the evaluation revision. Cases X24–X27 require the S0 parameter-limit rule and are excluded automatically until the active schema accepts that rule. The remaining refund cases test draft generation and catalog validation, without exercising a refund gateway.

```bash
python -m experiments.extraction.evaluate
python -m experiments.extraction.evaluate --provider openai --case X24 --limit 1 --output experiments/results/extraction/openai-smoke.jsonl
```

Create the output directory before a live run. Each selected case makes one request, with no automatic retries. The evaluator requires a new output path and a positive request limit. Plan a live evaluation using the provider's current token pricing and the selected case count. Begin with one request and record usage before estimating a full batch.

Precision, recall and F1 compare semantic units over role, action, resource, tool, recipient and channel. The comparison ignores rule IDs and set ordering, and treats a rule with multiple selector values like equivalent single-selector rules. Schema validity is the fraction of proposed rules accepted by the strict PolicyRule validator before catalog filtering. API error rate includes unusable provider envelopes. Ambiguity recall and false-positive rate compare the ambiguity warning against labels in the fixture.

The extractor withholds a matching tool grant when a proposed amount limit fails validation, so dropping an invalid cap cannot leave that same draft with the corresponding uncapped grant. A model can omit the cap altogether. Review the source alongside each draft and measure missing restrictions separately.

The over-permission review rate flags unexpected allow units and missing deny or approval units. It is a conservative triage measure. Review each flagged case before drawing a security conclusion, since a stricter allow can differ from the gold rule. Missing-rule rate uses unmatched gold units. An undefined denominator yields JSON null. Raw rows preserve gold rules, accepted rules, warnings, validation counts, model and Git provenance. Current fixture runs also retain redacted candidate objects and schema error codes for diagnosis.

Development smoke output and the finals handoff are documented in [the research handoff](FINALS_RESEARCH_HANDOFF.md). A clean integration commit is required for final reporting.
