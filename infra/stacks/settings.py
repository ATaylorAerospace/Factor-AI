"""Knowledge base and Aurora settings, read from CDK context.

Every value lives in the ``context`` block of ``infra/cdk.json`` and can be
overridden per deployment with ``cdk deploy -c name=value``. No value is
defined in code: a key missing from the file is an error, so the configuration
file stays the single place the values live.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from constructs import Node

CDK_JSON = Path(__file__).resolve().parents[1] / "cdk.json"

KNOWLEDGE_BASES = ("s3vectors", "aurora")
PARSING_STRATEGIES = ("BEDROCK_FOUNDATION_MODEL", "BEDROCK_DATA_AUTOMATION")
SEARCH_TYPES = ("", "HYBRID", "SEMANTIC")
# Prefixes of cross-Region inference profile IDs (us.anthropic..., global....).
INFERENCE_PROFILE_PREFIX = re.compile(r"^(us|eu|ca|au|jp|in|apac|global|us-gov)\.")
_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")


def load_cdk_context() -> dict:
    """The ``context`` block of infra/cdk.json (used by tests to build an App)."""
    return json.loads(CDK_JSON.read_text())["context"]


def _as_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes")


@dataclass(frozen=True)
class KnowledgeBaseSettings:
    active_knowledge_base: str
    embedding_model_id: str
    embedding_dimension: int
    embedding_data_type: str
    parsing_strategy: str
    parsing_model_id: str
    parent_chunk_tokens: int
    child_chunk_tokens: int
    chunk_overlap_tokens: int
    number_of_results: int
    search_type: str
    retry_budget_seconds: int
    tool_timeout_seconds: int
    metadata_filtering: bool
    aurora_engine_version: str
    aurora_min_capacity_acu: float
    aurora_max_capacity_acu: float
    aurora_auto_pause_seconds: int
    aurora_database_name: str
    aurora_table_name: str
    aurora_deletion_protection: bool

    @classmethod
    def from_context(cls, node: Node) -> KnowledgeBaseSettings:
        # The cdk CLI passes cdk.json's context in; a direct ``python app.py`` or a
        # test does not, so read the same file here. Either way the file is the
        # only place the values are defined.
        file_context = load_cdk_context()

        def get(key: str):
            value = node.try_get_context(key)
            if value is None:
                value = file_context.get(key)
            if value is None:
                raise ValueError(f"Missing CDK context value {key!r}; define it in infra/cdk.json")
            return value

        settings = cls(
            active_knowledge_base=str(get("active_knowledge_base")).lower(),
            embedding_model_id=str(get("kb_embedding_model_id")),
            embedding_dimension=int(get("kb_embedding_dimension")),
            embedding_data_type=str(get("kb_embedding_data_type")).upper(),
            parsing_strategy=str(get("kb_parsing_strategy")).upper(),
            parsing_model_id=str(get("kb_parsing_model_id")),
            parent_chunk_tokens=int(get("kb_parent_chunk_tokens")),
            child_chunk_tokens=int(get("kb_child_chunk_tokens")),
            chunk_overlap_tokens=int(get("kb_chunk_overlap_tokens")),
            number_of_results=int(get("kb_number_of_results")),
            search_type=str(get("kb_search_type")).upper(),
            retry_budget_seconds=int(get("kb_retry_budget_seconds")),
            tool_timeout_seconds=int(get("kb_tool_timeout_seconds")),
            metadata_filtering=_as_bool(get("kb_metadata_filtering")),
            aurora_engine_version=str(get("aurora_engine_version")),
            aurora_min_capacity_acu=float(get("aurora_min_capacity_acu")),
            aurora_max_capacity_acu=float(get("aurora_max_capacity_acu")),
            aurora_auto_pause_seconds=int(get("aurora_auto_pause_seconds")),
            aurora_database_name=str(get("aurora_database_name")),
            aurora_table_name=str(get("aurora_table_name")),
            aurora_deletion_protection=_as_bool(get("aurora_deletion_protection")),
        )
        settings.validate()
        return settings

    def validate(self) -> None:
        def check(condition: bool, message: str) -> None:
            if not condition:
                raise ValueError(f"Invalid knowledge base settings: {message}")

        check(self.active_knowledge_base in KNOWLEDGE_BASES,
              f"active_knowledge_base must be one of {KNOWLEDGE_BASES}")
        check(self.parsing_strategy in PARSING_STRATEGIES,
              f"kb_parsing_strategy must be one of {PARSING_STRATEGIES}")
        check(self.search_type in SEARCH_TYPES, f"kb_search_type must be one of {SEARCH_TYPES}")
        check(self.child_chunk_tokens < self.parent_chunk_tokens,
              "the child chunk must be smaller than the parent chunk")
        check(0 <= self.chunk_overlap_tokens < self.child_chunk_tokens,
              "the overlap must be smaller than the child chunk")
        check(1 <= self.number_of_results <= 100, "kb_number_of_results must be 1-100")
        check(self.retry_budget_seconds >= 60,
              "kb_retry_budget_seconds must allow at least 60 seconds for a paused database")
        check(self.tool_timeout_seconds > self.retry_budget_seconds,
              "kb_tool_timeout_seconds must exceed the retry budget")
        check(0 <= self.aurora_min_capacity_acu <= self.aurora_max_capacity_acu,
              "Aurora minimum capacity must not exceed the maximum")
        check(_IDENTIFIER.match(self.aurora_database_name) is not None,
              "aurora_database_name must be a plain lowercase identifier")
        parts = self.aurora_table_name.split(".")
        check(len(parts) == 2 and all(_IDENTIFIER.match(p) for p in parts),
              "aurora_table_name must be schema.table in plain lowercase identifiers")
        if self.parsing_strategy == "BEDROCK_FOUNDATION_MODEL":
            check(bool(self.parsing_model_id), "kb_parsing_model_id is required")

    @property
    def aurora_schema(self) -> str:
        return self.aurora_table_name.split(".")[0]

    @property
    def parsing_model_is_inference_profile(self) -> bool:
        return INFERENCE_PROFILE_PREFIX.match(self.parsing_model_id) is not None

    @property
    def parsing_base_model_id(self) -> str:
        """The foundation model behind the parsing model (profile prefix removed)."""
        return INFERENCE_PROFILE_PREFIX.sub("", self.parsing_model_id)
