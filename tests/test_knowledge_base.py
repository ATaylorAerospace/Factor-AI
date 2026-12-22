"""Tests for the Bedrock Knowledge Base client, tool, and corpus sync helpers."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from factor.aws.knowledge_base import BedrockKnowledgeBase, KnowledgeBaseNotConfigured


def _kb(**kwargs) -> BedrockKnowledgeBase:
    kb = BedrockKnowledgeBase(
        knowledge_base_id=kwargs.get("knowledge_base_id", "KB123"),
        data_source_id=kwargs.get("data_source_id", "DS123"),
        region_name="us-west-2",
    )
    kb._runtime_client = MagicMock()
    kb._agent_client = MagicMock()
    return kb


def test_retrieve_maps_results():
    kb = _kb()
    kb._runtime_client.retrieve.return_value = {
        "retrievalResults": [
            {
                "content": {"text": "Liability is capped at fees paid."},
                "score": 0.82,
                "location": {"s3Location": {"uri": "s3://bucket/corpus/deal_001/msa.pdf"}},
                "metadata": {"deal_id": "deal_001"},
            },
        ],
    }

    hits = kb.retrieve("liability cap", top_k=3)

    assert hits == [{
        "content": "Liability is capped at fees paid.",
        "content_type": "TEXT",
        "score": 0.82,
        "source_uri": "s3://bucket/corpus/deal_001/msa.pdf",
        "image_uris": [],
        "metadata": {"deal_id": "deal_001"},
    }]
    call = kb._runtime_client.retrieve.call_args.kwargs
    assert call["knowledgeBaseId"] == "KB123"
    assert call["retrievalQuery"] == {"text": "liability cap"}
    assert call["retrievalConfiguration"]["vectorSearchConfiguration"]["numberOfResults"] == 3


def test_retrieve_caps_top_k():
    kb = _kb()
    kb._runtime_client.retrieve.return_value = {"retrievalResults": []}
    kb.retrieve("q", top_k=500)
    config = kb._runtime_client.retrieve.call_args.kwargs["retrievalConfiguration"]
    assert config["vectorSearchConfiguration"]["numberOfResults"] == 20


def test_retrieve_requires_configuration(monkeypatch):
    from factor.config import settings

    monkeypatch.setattr(settings, "bedrock_knowledge_base_id", "")
    kb = BedrockKnowledgeBase(region_name="us-west-2")
    with pytest.raises(KnowledgeBaseNotConfigured):
        kb.retrieve("anything")


def test_start_ingestion_requires_data_source(monkeypatch):
    from factor.config import settings

    monkeypatch.setattr(settings, "bedrock_kb_data_source_id", "")
    kb = BedrockKnowledgeBase(knowledge_base_id="KB123", region_name="us-west-2")
    with pytest.raises(KnowledgeBaseNotConfigured):
        kb.start_ingestion()


def test_start_ingestion_and_status():
    kb = _kb()
    kb._agent_client.start_ingestion_job.return_value = {
        "ingestionJob": {"ingestionJobId": "JOB1", "status": "STARTING"},
    }
    kb._agent_client.get_ingestion_job.return_value = {
        "ingestionJob": {
            "ingestionJobId": "JOB1",
            "status": "COMPLETE",
            "statistics": {"numberOfNewDocumentsIndexed": 20},
        },
    }

    assert kb.start_ingestion() == {"job_id": "JOB1", "status": "STARTING"}
    kb._agent_client.start_ingestion_job.assert_called_once_with(
        knowledgeBaseId="KB123", dataSourceId="DS123",
    )
    status = kb.get_ingestion_status("JOB1")
    assert status["status"] == "COMPLETE"
    assert status["statistics"] == {"numberOfNewDocumentsIndexed": 20}


def test_client_never_creates_a_knowledge_base():
    """The runtime path must not be able to create a KB (and so pick a vector store)."""
    source = Path(BedrockKnowledgeBase.__module__.replace(".", "/"))
    text = (Path(__file__).resolve().parents[1] / "src" / source).with_suffix(".py").read_text()
    assert "create_knowledge_base" not in text
    assert "opensearch" not in text.lower()


def _load_sync_corpus():
    path = Path(__file__).resolve().parents[1] / "scripts" / "sync_corpus.py"
    spec = importlib.util.spec_from_file_location("sync_corpus", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_sync_corpus_finds_documents_and_sidecars(tmp_path):
    sync_corpus = _load_sync_corpus()
    deal = tmp_path / "deal_001"
    deal.mkdir()
    (deal / "nda.pdf").write_bytes(b"%PDF")
    (deal / "nda.pdf.metadata.json").write_text("{}")
    (deal / "notes.xlsx").write_bytes(b"x")

    files = sync_corpus.find_corpus_files(tmp_path)

    assert [f.name for f in files] == ["nda.pdf", "nda.pdf.metadata.json"]
    assert sync_corpus.corpus_key(tmp_path, deal / "nda.pdf", "corpus/") == "corpus/deal_001/nda.pdf"
