# Synthetic Contract Corpus

A corpus of **200 synthetic contracts in 20 deal rooms**, built to exercise and measure Factor end to end.

> ⚠️ Everything here is synthetic. Parties, people, and deals are invented. None of these are real agreements, and none of this is legal advice.

## Status

| Stage | State |
|-------|-------|
| Specs for all 200 documents (`specs/`, `manifest.jsonl`) | ✅ Generated and committed |
| Contract text written from the specs | ⏳ Not yet written |
| Rendering to PDF / DOCX / TXT | ⏳ Not yet built |
| Upload to S3 and Knowledge Base ingestion | ⏳ Waiting on the documents (`scripts/sync_corpus.py` is ready) |

## How it is built

1. **Specs first.** `scripts/generate_corpus_specs.py` produces a deterministic spec for every document (seed 42). A spec states what the contract must contain, so it doubles as the answer key.
2. **Contract text from specs.** Each contract is written by Claude from its spec, with varied drafting styles, then checked back against the spec. The text is written by a model rather than templates on purpose: Factor's detection and scoring are keyword based, and templates that reuse those keywords would make every test pass trivially.
3. **Render.** Documents are saved as PDF, DOCX, or TXT under `documents/<deal_id>/`, at the `file_path` given in the spec. That folder is git-ignored; the documents live in S3, not in this repository.
4. **Load.** `python scripts/sync_corpus.py data/corpus/documents --wait` uploads them to the `corpus/` prefix and runs Knowledge Base ingestion (Amazon S3 Vectors store).

## What is in the corpus

| Dimension | Mix |
|-----------|-----|
| Deal rooms | 20, each with 10 documents sharing a buyer, a target, and counterparties |
| Document types | NDA, lease, loan, merger, employment, license, supply (28 or 29 each) |
| Formats | 100 PDF, 70 DOCX, 30 TXT |
| Difficulty | 120 clean, 50 paraphrased, 20 decoy, 10 stress |
| Missing provisions | 70 documents complete; 130 omit one to three provisions from the app's checklist for that type |
| Planted risk signals | 545, drawn from `data/risk_rubric.json` |
| Cross-document conflicts | 16 deal rooms have a governing-law and/or liability-cap conflict; 4 are fully consistent controls |

Difficulty levels:

- **clean** — standard drafting; planted risk signals appear verbatim.
- **paraphrased** — risk signals are reworded, so keyword matching alone should miss some.
- **decoy** — trigger words appear outside their own clause, to measure false positives.
- **stress** — long documents (20 to 30 pages) with irregular numbering, schedules, and tables.

## Files

- `specs/deal_NNN.json` — one deal room: parties, base governing law and liability cap, planted inconsistencies, and ten document specs.
- `manifest.jsonl` — one line per document, for quick filtering.

Each document spec has: `doc_id`, `deal_id`, `doc_type`, `format`, `file_path`, `difficulty`, `parties`, `governing_law`, `liability_cap`, `provisions_present`, `provisions_missing`, `risk_signals`, `target_pages`, and `is_synthetic`.

## Regenerating

```bash
python scripts/generate_corpus_specs.py            # default seed 42, writes data/corpus/
```

`tests/test_corpus_specs.py` fails if the committed specs differ from what the generator produces, so edit the generator and regenerate rather than editing spec files by hand.
