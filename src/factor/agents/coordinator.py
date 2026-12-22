"""Coordinator Agent — orchestrates the Factor agent system."""

from __future__ import annotations

import logging
import uuid
from pathlib import Path

from strands import Agent, tool
from strands.models.bedrock import BedrockModel

from factor.agents.prompts import COORDINATOR_PROMPT
from factor.config import settings
from factor.harness.circuit_breaker import CircuitBreaker
from factor.harness.model_wrapper import GuardedBedrockModel
from factor.tools.parsing import parse_pdf, parse_docx
from factor.tools.chunking import chunk_provisions
from factor.tools.detection import detect_provision_type
from factor.tools.doc_type import infer_doc_type
from factor.tools.scoring import score_risk
from factor.tools.gaps import find_gaps
from factor.tools.comparison import compare_across_documents
from factor.tools.rag import search_synthetic_knowledge
from factor.tools.export import build_risk_report, export_excel, export_html

logger = logging.getLogger(__name__)


@tool
def ingest_documents(file_paths: list[str]) -> dict:
    """Parse and chunk a batch of documents.

    Determines file type and routes to the appropriate parser,
    then chunks each document into provisions.

    Args:
        file_paths: List of file paths to ingest.

    Returns:
        Dictionary mapping document IDs to their parsed provisions.
    """
    results = {}

    for fpath in file_paths:
        doc_id = str(uuid.uuid4())
        path = Path(fpath)
        ext = path.suffix.lower()

        try:
            if ext == ".pdf":
                parsed = parse_pdf(file_path=fpath)
            elif ext == ".docx":
                parsed = parse_docx(file_path=fpath)
            else:
                parsed = {
                    "text": path.read_text(encoding="utf-8", errors="replace"),
                    "filename": path.name,
                }
        except Exception as exc:  # noqa: BLE001 - corrupt, encrypted, or mislabeled file
            parsed = {"error": f"Could not read file ({type(exc).__name__}): {exc}"}

        if not parsed.get("error") and not parsed.get("text", "").strip():
            parsed["error"] = "No extractable text (scanned image?). Run OCR and retry."

        if parsed.get("error"):
            results[doc_id] = {"error": parsed["error"], "filename": path.name}
            continue

        text = parsed.get("text", "")
        doc_type = infer_doc_type(text, path.name)
        provisions = chunk_provisions(text=text, doc_type=doc_type)

        results[doc_id] = {
            "filename": parsed.get("filename", path.name),
            "doc_type": doc_type,
            "page_count": parsed.get("pages", 0),
            "provisions": provisions,
            "provision_count": len(provisions),
        }

    logger.info("Ingested %d documents", len(results))
    return results


@tool
def analyze_provisions(documents: dict) -> dict:
    """Run full analysis on ingested documents.

    Detects provision types, scores risks, finds gaps, and compares
    across documents.

    Args:
        documents: Dictionary from ingest_documents output.

    Returns:
        Complete analysis results.
    """
    all_risk_scores = []
    all_gaps = []
    provisions_by_doc = {}
    doc_labels = {}
    analyzed_docs = []
    skipped_documents = []

    for doc_id, doc_data in documents.items():
        filename = doc_data.get("filename", doc_id)
        if doc_data.get("error"):
            skipped_documents.append({
                "document_id": doc_id,
                "document": filename,
                "reason": doc_data["error"],
            })
            continue

        provisions = doc_data.get("provisions", [])
        doc_type = doc_data.get("doc_type", "unknown")
        detected_types = []

        for prov in provisions:
            detection = detect_provision_type(provision_text=prov["text"])
            prov["provision_type"] = detection["provision_type"]
            prov["detection_confidence"] = detection["confidence"]
            detected_types.append(detection["provision_type"])
            detected_types.extend(detection.get("heading_types", []))

            risk = score_risk(provision=prov)
            risk.update({
                "document_id": doc_id,
                "document": filename,
                "provision_type": prov["provision_type"],
                "excerpt": " ".join(prov["text"].split())[:240],
            })
            all_risk_scores.append(risk)

        gaps = find_gaps(detected_provisions=detected_types, doc_type=doc_type)
        for gap in gaps:
            gap["document_id"] = doc_id
            gap["document"] = filename
        all_gaps.extend(gaps)

        provisions_by_doc[doc_id] = provisions
        doc_labels[doc_id] = filename
        analyzed_docs.append({
            "document_id": doc_id,
            "document": filename,
            "doc_type": doc_type,
            "provisions_found": len(provisions),
        })

    comparison = compare_across_documents(
        provisions_by_doc=provisions_by_doc,
        doc_labels=doc_labels,
    )

    return {
        "risk_scores": all_risk_scores,
        "gaps": all_gaps,
        "comparisons": comparison.get("comparisons", []),
        "document_count": len(analyzed_docs),
        "documents": analyzed_docs,
        "skipped_documents": skipped_documents,
    }


@tool
def search_knowledge(query: str, domain: str | None = None) -> list[dict]:
    """Search the synthetic knowledge base for reference content.

    WARNING: All results are from synthetic dataset.

    Args:
        query: Search query.
        domain: Optional legal domain filter.

    Returns:
        List of synthetic knowledge results.
    """
    return search_synthetic_knowledge(query=query, domain=domain)


@tool
def generate_report(analysis_results: dict, output_dir: str = "./reports") -> dict:
    """Generate the final due diligence report.

    Args:
        analysis_results: Results from analyze_provisions.
        output_dir: Directory for exported files.

    Returns:
        Report dictionary with export paths.
    """
    report = build_risk_report(analysis_results=analysis_results)

    session_id = str(uuid.uuid4())[:8]
    excel_path = f"{output_dir}/report_{session_id}.xlsx"
    html_path = f"{output_dir}/report_{session_id}.html"

    export_excel(report=report, output_path=excel_path)
    export_html(report=report, output_path=html_path)

    report["exports"] = {
        "excel": excel_path,
        "html": html_path,
    }

    return report


def create_coordinator_agent(
    breaker: CircuitBreaker | None = None,
    extra_tools: list | None = None,
    messages: list | None = None,
) -> Agent:
    """Create and return the Coordinator Agent.

    The Coordinator orchestrates the full due diligence pipeline:
    ingest -> analyze -> search knowledge -> report.

    Args:
        breaker: Optional circuit breaker for financial guardrails.
        extra_tools: Additional tools, such as the S3 corpus fetcher and the
            tools served by AgentCore Gateway when running on AgentCore Runtime.
        messages: Prior conversation turns to resume from (AgentCore Memory).
    """
    model = BedrockModel(
        model_id=settings.bedrock_model_id,
        region_name=settings.aws_region,
    )

    if breaker is not None:
        model = GuardedBedrockModel(model, breaker)

    agent = Agent(
        model=model,
        system_prompt=COORDINATOR_PROMPT,
        tools=[
            ingest_documents,
            analyze_provisions,
            search_knowledge,
            generate_report,
            *(extra_tools or []),
        ],
        messages=messages or None,
    )

    logger.info("Created Coordinator Agent with model=%s guarded=%s extra_tools=%d",
                settings.bedrock_model_id, breaker is not None, len(extra_tools or []))
    return agent
