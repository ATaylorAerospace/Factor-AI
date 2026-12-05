"""Tests for the synthetic contract corpus spec generator."""

from __future__ import annotations

import importlib.util
import json
from collections import Counter
from pathlib import Path

import pytest

from factor.tools.gaps import STANDARD_CHECKLISTS

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_generator():
    path = REPO_ROOT / "scripts" / "generate_corpus_specs.py"
    spec = importlib.util.spec_from_file_location("generate_corpus_specs", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gen = _load_generator()


@pytest.fixture(scope="module")
def deals():
    return gen.generate_corpus(gen.DEFAULT_SEED)


@pytest.fixture(scope="module")
def documents(deals):
    return [doc for deal in deals for doc in deal["documents"]]


def test_corpus_is_200_documents_in_20_deals(deals, documents):
    assert len(deals) == 20
    assert all(len(deal["documents"]) == 10 for deal in deals)
    assert len(documents) == 200
    assert len({doc["doc_id"] for doc in documents}) == 200
    assert len({doc["file_path"] for doc in documents}) == 200


def test_generation_is_deterministic():
    assert gen.generate_corpus(7) == gen.generate_corpus(7)
    assert gen.generate_corpus(7) != gen.generate_corpus(8)


def test_mixes_are_exact(documents):
    assert Counter(d["difficulty"] for d in documents) == gen.DIFFICULTY_MIX
    assert Counter(d["format"] for d in documents) == gen.FORMAT_MIX
    by_type = Counter(d["doc_type"] for d in documents)
    assert set(by_type) == set(gen.DOC_TYPES)
    assert max(by_type.values()) - min(by_type.values()) <= 1


def test_provisions_partition_the_app_checklist(documents):
    for doc in documents:
        checklist = STANDARD_CHECKLISTS[doc["doc_type"]]
        present, missing = doc["provisions_present"], doc["provisions_missing"]
        assert not set(present) & set(missing)
        assert sorted(present + missing) == sorted(checklist)
        assert (doc["governing_law"] is None) == ("governing_law" in missing)
        assert (doc["liability_cap"] is None) == ("limitation_of_liability" not in present)


def test_risk_signals_come_from_the_rubric(documents):
    rubric = json.loads((REPO_ROOT / "data" / "risk_rubric.json").read_text())["provision_rubrics"]
    planted = 0
    for doc in documents:
        for signal in doc["risk_signals"]:
            planted += 1
            assert signal["provision_type"] in doc["provisions_present"]
            assert signal["signal"] in rubric[signal["provision_type"]][f"{signal['polarity']}_signals"]
            expected = "paraphrased" if doc["difficulty"] == "paraphrased" else "verbatim"
            assert signal["phrasing"] == expected
    assert planted > 200


def test_planted_inconsistencies_match_the_documents(deals):
    consistent = 0
    for deal in deals:
        docs = {doc["doc_id"]: doc for doc in deal["documents"]}
        if not deal["planted_inconsistencies"]:
            consistent += 1
        conflicting = {}
        for item in deal["planted_inconsistencies"]:
            assert item["majority_value"] != item["conflicting_value"]
            for doc_id in item["doc_ids"]:
                assert docs[doc_id][item["type"]] == item["conflicting_value"]
                conflicting.setdefault(item["type"], set()).add(doc_id)
        # Every document not named in an inconsistency agrees with the deal.
        for field in ("governing_law", "liability_cap"):
            for doc_id, doc in docs.items():
                if doc_id not in conflicting.get(field, set()) and doc[field] is not None:
                    assert doc[field] == deal[field]
    assert consistent >= 4  # control deal rooms


def test_five_percent_of_documents_have_an_image(documents):
    with_image = [doc for doc in documents if doc["image"] is not None]
    assert len(with_image) == 10  # 5% of 200
    for doc in with_image:
        assert doc["format"] in ("pdf", "docx")  # plain text cannot hold an image
        assert doc["image"]["kind"] == gen.IMAGE_KINDS[doc["doc_type"]][0]
        assert doc["image"]["is_synthetic"] is True


def test_everything_is_marked_synthetic(deals, documents):
    assert all(deal["is_synthetic"] for deal in deals)
    assert all(doc["is_synthetic"] for doc in documents)


def test_committed_specs_match_the_generator(deals):
    """data/corpus must be exactly what the generator produces for the default seed."""
    specs_dir = REPO_ROOT / "data" / "corpus" / "specs"
    for deal in deals:
        committed = json.loads((specs_dir / f"{deal['deal_id']}.json").read_text())
        assert committed == deal
    manifest = (REPO_ROOT / "data" / "corpus" / "manifest.jsonl").read_text().splitlines()
    assert len(manifest) == 200
