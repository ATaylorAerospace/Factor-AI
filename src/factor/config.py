"""Application configuration using pydantic-settings."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Factor application settings loaded from environment variables."""

    model_config = {"env_prefix": "", "env_file": ".env", "extra": "ignore"}

    # AWS
    aws_region: str = "us-west-2"
    aws_profile: str = "default"
    # Claude Sonnet 5.5 through the US geo inference profile. The bare model ID
    # only works in-Region in eu-west-2; elsewhere use a geo (us./eu./...) or
    # global. profile ID.
    bedrock_model_id: str = "us.anthropic.claude-sonnet-5-5"

    # Bedrock AgentCore. Values come from the FactorAgentCore CDK stack outputs
    # (scripts/deploy_agentcore.py writes them to .env.agentcore). Each feature
    # is off while its setting is empty.
    agentcore_runtime_arn: str = ""          # Runtime hosting factor.runtime.app
    agentcore_runtime_qualifier: str = "DEFAULT"
    agentcore_memory_id: str = ""            # Memory resource for conversation turns
    agentcore_gateway_url: str = ""          # Gateway MCP endpoint for shared tools

    # Bedrock Knowledge Base (managed RAG over the contract corpus). The IDs come
    # from the FactorKnowledgeBase CDK stack outputs: ActiveKnowledgeBaseId and
    # ActiveDataSourceId, or the Aurora/S3 Vectors pair explicitly. Pointing these
    # at the other knowledge base is how the application switches or rolls back.
    bedrock_knowledge_base_id: str = ""
    bedrock_kb_data_source_id: str = ""
    # Results requested per query. With hierarchical chunking this counts child
    # chunks; children that share a parent are merged, so fewer can come back.
    bedrock_kb_number_of_results: int = 15
    # "" lets Bedrock choose; "HYBRID" or "SEMANTIC" overrides it. Hybrid search
    # needs a store that supports it (Aurora does, S3 Vectors does not).
    bedrock_kb_search_type: Literal["", "HYBRID", "SEMANTIC"] = ""
    # Total time to keep retrying a call while a paused Aurora cluster resumes.
    bedrock_kb_retry_budget_seconds: float = 75.0
    factor_corpus_prefix: str = "corpus/"

    # Hallucination monitoring (scheduled Bedrock evaluation jobs; see the
    # FactorEvaluation CDK stack). The API only reads the stored summaries.
    factor_eval_dataset_key: str = "evaluation/datasets/golden_set.jsonl"
    factor_eval_summaries_prefix: str = "evaluation/summaries/"
    factor_eval_findings_prefix: str = "evaluation/findings/"

    # Application
    factor_env: Literal["development", "staging", "production"] = "development"
    factor_knowledge_path: str = "./data/chroma"
    factor_max_upload_mb: int = 50
    factor_max_batch_size: int = 100
    factor_log_level: str = "INFO"
    factor_s3_bucket: str = "factor-documents"
    factor_allowed_origins: str = "*"
    factor_session_ttl_hours: float = 24.0
    factor_max_sessions: int = 500

    # Phoenix / Guardrail Harness
    phoenix_enabled: bool = True
    phoenix_otlp_endpoint: str = "http://localhost:6006/v1/traces"
    guardrail_enabled: bool = True
    guardrail_session_budget_usd: float = 5.0
    guardrail_max_steps: int = 200
    guardrail_loop_window: int = 10
    guardrail_loop_threshold: int = 5
    guardrail_input_cost_per_1m: float = 3.0
    guardrail_output_cost_per_1m: float = 15.0

    # Cognito
    factor_cognito_user_pool_id: str = ""
    factor_cognito_client_id: str = ""

    @property
    def knowledge_dir(self) -> Path:
        return Path(self.factor_knowledge_path)

    @property
    def max_upload_bytes(self) -> int:
        return self.factor_max_upload_mb * 1024 * 1024

    @property
    def is_production(self) -> bool:
        return self.factor_env == "production"

    @property
    def cors_origins(self) -> list[str]:
        """Parse allowed origins from comma-separated string.

        A wildcard is only honoured outside production; a production deployment
        that has not configured explicit origins gets none rather than ``*``.
        """
        origins = [o.strip() for o in self.factor_allowed_origins.split(",") if o.strip()]
        if "*" in origins:
            return [] if self.is_production else ["*"]
        return origins

    @property
    def cors_allow_credentials(self) -> bool:
        """Credentials cannot be combined with a wildcard origin (CORS spec)."""
        return "*" not in self.cors_origins


settings = Settings()
