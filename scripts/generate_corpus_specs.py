#!/usr/bin/env python3
"""Generate the specs for the 200-document synthetic contract corpus.

Each spec says what a contract must contain: its type, parties, governing law,
liability cap, which provisions are present or deliberately missing, and which
risk signals are planted. The contract text is written from the spec, so the
spec is also the answer key for measuring Factor's detection, gap analysis,
risk scoring, and cross-document comparison.

The corpus is 20 deal rooms of 10 documents. Output is deterministic for a
given seed. With no ``--seed`` a new one is chosen and printed, so every run
produces a different corpus unless you ask for a particular one; keep the
printed seed if you need to regenerate the same specs later.

The specs are an answer key. They are written to ``data/corpus/``, which is
git-ignored: keep your specs and the documents built from them out of public
repositories.

WARNING: everything here is synthetic. Party names, people, and deals are
invented and must not be replaced with real ones.

Usage:
    python scripts/generate_corpus_specs.py [--seed N] [--out data/corpus]
"""

from __future__ import annotations

import argparse
import json
import random
import secrets
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from factor.tools.gaps import STANDARD_CHECKLISTS  # noqa: E402

DEAL_COUNT = 20
DOCS_PER_DEAL = 10
TOTAL_DOCS = DEAL_COUNT * DOCS_PER_DEAL

DOC_TYPES = ["nda", "lease", "loan", "merger", "employment", "license", "supply"]

# Exact corpus-wide mixes (each sums to TOTAL_DOCS).
DIFFICULTY_MIX = {"clean": 120, "paraphrased": 50, "decoy": 20, "stress": 10}
FORMAT_MIX = {"pdf": 100, "docx": 70, "txt": 30}

# 5% of the corpus embeds an image. Plain-text files cannot hold one, so image
# documents are drawn only from the PDF and DOCX documents.
IMAGE_DOC_COUNT = TOTAL_DOCS * 5 // 100
IMAGE_FORMATS = ("pdf", "docx")
IMAGE_KINDS = {
    "nda": ("company_seal", "Embossed-style company seal beside the signature block"),
    "lease": ("floor_plan", "Floor plan of the leased premises as an exhibit"),
    "loan": ("repayment_chart", "Repayment schedule chart as an exhibit"),
    "merger": ("structure_chart", "Post-closing corporate structure chart as an exhibit"),
    "employment": ("org_chart", "Reporting-line organization chart as an exhibit"),
    "license": ("trademark_specimen", "Specimen of the licensed mark as an exhibit"),
    "supply": ("product_diagram", "Labelled product diagram in the specifications schedule"),
}

DIFFICULTY_NOTES = {
    "clean": "Standard drafting. Planted risk signals appear verbatim.",
    "paraphrased": (
        "Planted risk signals are reworded (e.g. 'without limit' for 'unlimited'), "
        "so keyword matching alone should miss some of them."
    ),
    "decoy": (
        "Contains trigger words outside their own clause (e.g. 'termination' "
        "mentioned inside the notice clause) to measure false positives."
    ),
    "stress": "Long document with irregular numbering, schedules, and tables.",
}

GOVERNING_LAWS = [
    "Delaware", "New York", "California", "Texas", "Illinois",
    "Massachusetts", "Washington", "England and Wales", "Ontario", "Singapore",
]
LIABILITY_CAPS = [
    "fees paid in the preceding 12 months", "$250,000", "$500,000",
    "$1,000,000", "$2,500,000", "$5,000,000", "two times annual fees",
]

# Invented name parts. Combined names are fictitious by construction.
_NAME_HEADS = [
    "Alder", "Brack", "Corvel", "Dunmar", "Eskel", "Farrow", "Garnet", "Halden",
    "Ilvane", "Jorvik", "Keswin", "Lorrin", "Marlow", "Norvane", "Ostrel",
    "Pelham", "Quillon", "Ravenel", "Sorrel", "Tavish", "Ulvar", "Vanterre",
    "Wexmoor", "Yarrow", "Zephren",
]
_NAME_TAILS = ["wick", "stone", "field", "mere", "gate", "holt", "ridge", "vale", "ford", "crest"]
_COMPANY_SUFFIXES = [
    "Holdings LLC", "Industries Inc.", "Logistics Ltd.", "Systems Corp.",
    "Capital Partners LP", "Biosciences Inc.", "Properties LLC", "Technologies Inc.",
]
_GIVEN_NAMES = ["Maren", "Tobin", "Elska", "Corwin", "Ysolde", "Davor", "Linnea", "Osric"]


def _load_rubric() -> dict:
    data = json.loads((REPO_ROOT / "data" / "risk_rubric.json").read_text())
    return data["provision_rubrics"]


def _expand_mix(mix: dict[str, int], rng: random.Random) -> list[str]:
    items = [name for name, count in mix.items() for _ in range(count)]
    rng.shuffle(items)
    return items


def _company(rng: random.Random, used: set[str]) -> str:
    while True:
        name = f"{rng.choice(_NAME_HEADS)}{rng.choice(_NAME_TAILS)} {rng.choice(_COMPANY_SUFFIXES)}"
        if name not in used:
            used.add(name)
            return name


def _person(rng: random.Random) -> str:
    return f"{rng.choice(_GIVEN_NAMES)} {rng.choice(_NAME_HEADS)}{rng.choice(_NAME_TAILS)}"


def _plant_risk_signals(
    present: list[str], rubric: dict, difficulty: str, rng: random.Random
) -> list[dict]:
    """Choose risk signals to plant in roughly half of the scoreable provisions."""
    signals = []
    for provision in present:
        entry = rubric.get(provision)
        if not entry or rng.random() < 0.5:
            continue
        polarity = "high_risk" if rng.random() < 0.55 else "low_risk"
        signals.append({
            "provision_type": provision,
            "polarity": polarity,
            "signal": rng.choice(entry[f"{polarity}_signals"]),
            "phrasing": "paraphrased" if difficulty == "paraphrased" else "verbatim",
        })
    return signals


def _build_document(
    *, deal: dict, index: int, doc_type: str, difficulty: str, fmt: str,
    rubric: dict, rng: random.Random,
) -> dict:
    checklist = STANDARD_CHECKLISTS[doc_type]
    # About 30% of documents are complete; the rest omit 1-3 checklist provisions.
    missing_count = 0 if rng.random() < 0.3 else rng.randint(1, 3)
    missing = sorted(rng.sample(checklist, missing_count))
    present = [p for p in checklist if p not in missing]

    counterparty = deal["target"] if index % 2 else deal["counterparties"][index % 3]
    parties = [deal["buyer"], counterparty]
    if doc_type == "employment":
        parties = [deal["target"], _person(rng)]

    doc_id = f"{deal['deal_id']}_doc_{index:02d}"
    return {
        "doc_id": doc_id,
        "deal_id": deal["deal_id"],
        "doc_type": doc_type,
        "format": fmt,
        "file_path": f"{deal['deal_id']}/{doc_id}_{doc_type}.{fmt}",
        "difficulty": difficulty,
        "difficulty_note": DIFFICULTY_NOTES[difficulty],
        "parties": parties,
        # None when the clause that would state it is deliberately missing.
        "governing_law": deal["governing_law"] if "governing_law" in present else None,
        "liability_cap": (
            deal["liability_cap"] if "limitation_of_liability" in present else None
        ),
        "provisions_present": present,
        "provisions_missing": missing,
        "risk_signals": _plant_risk_signals(present, rubric, difficulty, rng),
        "target_pages": rng.randint(20, 30) if difficulty == "stress" else rng.randint(4, 9),
        "image": None,
        "is_synthetic": True,
    }


def _plant_inconsistencies(deal: dict, rng: random.Random) -> None:
    """Make some documents disagree with the rest of the deal room.

    One deal in five is left fully consistent as a control.
    """
    deal["planted_inconsistencies"] = []
    if deal["number"] % 5 == 0:
        return

    docs = deal["documents"]
    with_law = [d for d in docs if "governing_law" in d["provisions_present"]]
    if len(with_law) >= 4 and rng.random() < 0.8:
        other_law = rng.choice([law for law in GOVERNING_LAWS if law != deal["governing_law"]])
        chosen = rng.sample(with_law, 2)
        for doc in chosen:
            doc["governing_law"] = other_law
        deal["planted_inconsistencies"].append({
            "type": "governing_law",
            "majority_value": deal["governing_law"],
            "conflicting_value": other_law,
            "doc_ids": sorted(d["doc_id"] for d in chosen),
        })

    capped = [d for d in docs if "limitation_of_liability" in d["provisions_present"]]
    if capped and (rng.random() < 0.6 or not deal["planted_inconsistencies"]):
        other_cap = rng.choice([cap for cap in LIABILITY_CAPS if cap != deal["liability_cap"]])
        doc = rng.choice(capped)
        doc["liability_cap"] = other_cap
        deal["planted_inconsistencies"].append({
            "type": "liability_cap",
            "majority_value": deal["liability_cap"],
            "conflicting_value": other_cap,
            "doc_ids": [doc["doc_id"]],
        })


def _assign_images(deals: list[dict], seed: int) -> None:
    """Mark exactly IMAGE_DOC_COUNT PDF/DOCX documents as containing an image.

    Uses its own random stream so the rest of the spec does not change when the
    image share does.
    """
    rng = random.Random(f"{seed}-images")
    eligible = [
        doc for deal in deals for doc in deal["documents"] if doc["format"] in IMAGE_FORMATS
    ]
    for doc in rng.sample(eligible, IMAGE_DOC_COUNT):
        kind, description = IMAGE_KINDS[doc["doc_type"]]
        doc["image"] = {
            "kind": kind,
            "description": description,
            # The image is generated for the corpus; it must not be a real
            # logo, seal, signature, photograph, or plan.
            "is_synthetic": True,
        }


def generate_corpus(seed: int) -> list[dict]:
    """Return the full corpus as a list of deal-room specs."""
    rng = random.Random(seed)
    rubric = _load_rubric()
    difficulties = _expand_mix(DIFFICULTY_MIX, rng)
    formats = _expand_mix(FORMAT_MIX, rng)
    # Cycle the seven types so each appears 28 or 29 times across the corpus.
    doc_types = [DOC_TYPES[i % len(DOC_TYPES)] for i in range(TOTAL_DOCS)]
    used_names: set[str] = set()

    deals = []
    for number in range(1, DEAL_COUNT + 1):
        deal = {
            "deal_id": f"deal_{number:03d}",
            "number": number,
            "deal_name": f"Project {rng.choice(_NAME_HEADS)}{rng.choice(_NAME_TAILS)}",
            "buyer": _company(rng, used_names),
            "target": _company(rng, used_names),
            "counterparties": [_company(rng, used_names) for _ in range(3)],
            "governing_law": rng.choice(GOVERNING_LAWS),
            "liability_cap": rng.choice(LIABILITY_CAPS),
            "is_synthetic": True,
        }
        deal["documents"] = []
        for index in range(1, DOCS_PER_DEAL + 1):
            position = (number - 1) * DOCS_PER_DEAL + (index - 1)
            deal["documents"].append(_build_document(
                deal=deal, index=index, doc_type=doc_types[position],
                difficulty=difficulties[position], fmt=formats[position],
                rubric=rubric, rng=rng,
            ))
        _plant_inconsistencies(deal, rng)
        del deal["number"]
        deals.append(deal)
    _assign_images(deals, seed)
    return deals


def write_corpus(deals: list[dict], out_dir: Path) -> int:
    """Write one spec file per deal plus a one-line-per-document manifest."""
    specs_dir = out_dir / "specs"
    specs_dir.mkdir(parents=True, exist_ok=True)
    manifest_lines = []
    for deal in deals:
        (specs_dir / f"{deal['deal_id']}.json").write_text(json.dumps(deal, indent=2) + "\n")
        for doc in deal["documents"]:
            manifest_lines.append(json.dumps({
                "doc_id": doc["doc_id"],
                "deal_id": doc["deal_id"],
                "doc_type": doc["doc_type"],
                "format": doc["format"],
                "difficulty": doc["difficulty"],
                "file_path": doc["file_path"],
                "provisions_missing": doc["provisions_missing"],
                "risk_signal_count": len(doc["risk_signals"]),
                "has_image": doc["image"] is not None,
                "is_synthetic": True,
            }))
    (out_dir / "manifest.jsonl").write_text("\n".join(manifest_lines) + "\n")
    return len(manifest_lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate synthetic contract corpus specs")
    parser.add_argument(
        "--seed", type=int, default=None,
        help="Seed to reproduce an earlier run; omitted, a new one is chosen and printed",
    )
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "data" / "corpus")
    args = parser.parse_args()

    seed = args.seed if args.seed is not None else secrets.randbelow(2**31)
    count = write_corpus(generate_corpus(seed), args.out)
    print(f"Wrote specs for {count} documents in {DEAL_COUNT} deal rooms to {args.out}")
    print(f"Seed: {seed} (pass --seed {seed} to regenerate exactly these specs)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
