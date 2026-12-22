# Synthetic Contract Corpus

Tooling for building a corpus of **200 synthetic contracts in 20 deal rooms**, to exercise and measure Factor end to end.

> ⚠️ Everything here is synthetic. Parties, people, and deals are invented. None of these are real agreements, and none of this is legal advice.

## Status and availability

| Stage | State |
|-------|-------|
| Tooling: spec generator, golden-set builder, corpus sync | ✅ In this repository |
| Specs and manifest (the answer key) | 🔒 Maintained privately, **not distributed** |
| Contract documents (text, PDF / DOCX / TXT) | 🔒 Built — maintained privately, **not distributed** |

> 📌 **No corpus is published here: not the contract documents, and not the specs or question sets that act as their answer key. None of it is available on request.** This repository publishes the method only. To run Factor against a corpus, **use your own documents**: generate your own specs and documents with the tooling below, or point `scripts/sync_corpus.py` at a folder of contracts you are entitled to use.

## How it is built

1. **Specs first.** `scripts/generate_corpus_specs.py` produces a spec for every document. Each run picks a new seed and prints it, so your corpus is your own; pass `--seed` to reproduce an earlier run. A spec states what the contract must contain, so it doubles as the answer key and is written to a git-ignored folder.
2. **Contract text from specs.** Each contract is written by Claude from its spec, with varied drafting styles, then checked back against the spec. The text is written by a model rather than templates on purpose: Factor's detection and scoring are keyword based, and templates that reuse those keywords would make every test pass trivially.
3. **Render.** Documents are saved as PDF, DOCX, or TXT under `documents/<deal_id>/`, at the `file_path` given in the spec. That folder is git-ignored, so documents you build are never committed.
4. **Load.** `python scripts/sync_corpus.py data/corpus/documents --wait` uploads your documents to your own bucket's `corpus/` prefix and runs Knowledge Base ingestion for whichever knowledge base the environment points at (S3 Vectors or Aurora).

These steps describe how a corpus is produced so that you can build your own.

## What a generated corpus contains

| Dimension | Mix |
|-----------|-----|
| Deal rooms | 20, each with 10 documents sharing a buyer, a target, and counterparties |
| Document types | NDA, lease, loan, merger, employment, license, supply (28 or 29 each) |
| Formats | 100 PDF, 70 DOCX, 30 TXT |
| Difficulty | 120 clean, 50 paraphrased, 20 decoy, 10 stress |
| Missing provisions | 70 documents complete; 130 omit one to three provisions from the app's checklist for that type |
| Planted risk signals | 545, drawn from `data/risk_rubric.json` |
| Embedded images | 10 documents (5%), PDF and DOCX only: structure charts, org charts, repayment charts, a floor plan, a trademark specimen, a product diagram |
| Cross-document conflicts | 16 deal rooms have a governing-law and/or liability-cap conflict; 4 are fully consistent controls |

Difficulty levels:

- **clean** — standard drafting; planted risk signals appear verbatim.
- **paraphrased** — risk signals are reworded, so keyword matching alone should miss some.
- **decoy** — trigger words appear outside their own clause, to measure false positives.
- **stress** — long documents (20 to 30 pages) with irregular numbering, schedules, and tables.

## Files the generator writes

Both are git-ignored, along with `documents/` and `data/evaluation/`.

- `specs/deal_NNN.json` — one deal room: parties, base governing law and liability cap, planted inconsistencies, and ten document specs.
- `manifest.jsonl` — one line per document, for quick filtering.

Each document spec has: `doc_id`, `deal_id`, `doc_type`, `format`, `file_path`, `difficulty`, `parties`, `governing_law`, `liability_cap`, `provisions_present`, `provisions_missing`, `risk_signals`, `target_pages`, `image`, and `is_synthetic`.

`image` is `null` for 190 documents. For the other 10 it gives the kind of image and a description. Every image is generated for the corpus and must not be a real logo, seal, signature, photograph, or plan. Plain-text documents never have one. The Knowledge Base default parser indexes text only, so these documents show what is lost when a contract carries content in an image.

## Generating your own

```bash
python scripts/generate_corpus_specs.py              # new seed each run, printed at the end
python scripts/generate_corpus_specs.py --seed 12345 # reproduce an earlier run exactly
python scripts/build_eval_dataset.py                 # golden question set from your specs
```

`tests/test_corpus_specs.py` checks the properties every generated corpus must have (exact mixes, checklist coverage, planted conflicts) and that no specs, manifest, documents, or golden set are ever committed.
