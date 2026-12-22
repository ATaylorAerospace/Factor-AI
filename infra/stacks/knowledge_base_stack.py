"""Knowledge Base stack — managed Bedrock RAG over the contract corpus.

Two knowledge bases over the same S3 corpus prefix, side by side:

* **S3 Vectors** (original): default text parser, fixed-size chunks.
* **Aurora** (new): Aurora PostgreSQL Serverless v2 with pgvector, hierarchical
  chunking, and a multimodal parser so content inside images is searchable.
  Extracted images are stored in a separate multimodal bucket.

A knowledge base's storage and a data source's chunking cannot be changed after
creation, which is why the Aurora one is new rather than a modification. The
``active_knowledge_base`` setting chooses which one the agents and evaluation
jobs use, so switching over and rolling back are both configuration changes.

No OpenSearch resource is created here, and ``enforce_allowed_vector_stores``
(see guards.py) raises before synthesis if one is ever added anywhere in the app.
"""

from constructs import Construct
import aws_cdk as cdk
from aws_cdk import (
    aws_bedrock as bedrock,
    aws_iam as iam,
    aws_s3 as s3,
    aws_s3vectors as s3vectors,
)

from stacks.guards import RDS, S3_VECTORS
from stacks.settings import KnowledgeBaseSettings

CORPUS_PREFIX = "corpus/"
INDEX_NAME = "factor-contracts"
# Column names of the pgvector table created by infra/lambda/kb_schema.
AURORA_FIELDS = {
    "primary_key_field": "id",
    "vector_field": "embedding",
    "text_field": "chunks",
    "metadata_field": "metadata",
    "custom_metadata_field": "custom_metadata",
}


class KnowledgeBaseStack(cdk.Stack):
    """Bedrock Knowledge Bases (S3 Vectors and Aurora) for the contract corpus."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        storage_stack,
        aurora_stack,
        settings: KnowledgeBaseSettings,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self.settings = settings
        # The pgvector table must exist before Bedrock validates the Aurora
        # knowledge base, so the whole Aurora stack (cluster and schema) goes first.
        self.add_stack_dependency(aurora_stack)

        documents_bucket = storage_stack.documents_bucket
        cluster_arn = aurora_stack.cluster.cluster_arn
        bedrock_user_secret = aurora_stack.bedrock_user_secret
        embedding_model_arn = (
            f"arn:{self.partition}:bedrock:{self.region}::foundation-model/"
            f"{settings.embedding_model_id}"
        )

        # --- Multimodal storage: images the parser extracts from the documents ---
        # A separate bucket, so extracted images are never ingested as documents.
        self.multimodal_bucket = s3.Bucket(
            self, "MultimodalBucket",
            encryption=s3.BucketEncryption.S3_MANAGED,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            removal_policy=cdk.RemovalPolicy.RETAIN,
        )

        # --- Vector store: Amazon S3 Vectors (usage-billed, no standing cost) ---
        self.vector_bucket = s3vectors.CfnVectorBucket(
            self, "VectorBucket",
            vector_bucket_name=f"factor-vectors-{self.account}-{self.region}",
        )

        self.vector_index = s3vectors.CfnIndex(
            self, "VectorIndex",
            vector_bucket_arn=self.vector_bucket.attr_vector_bucket_arn,
            index_name=INDEX_NAME,
            data_type="float32",
            dimension=settings.embedding_dimension,
            distance_metric="cosine",
            # Bedrock stores each chunk's text and its own bookkeeping as vector
            # metadata. Filterable metadata is capped at 2 KB per vector, so
            # these keys must be non-filterable or ingestion of normal-sized
            # chunks fails. This cannot be changed after the index is created.
            metadata_configuration=s3vectors.CfnIndex.MetadataConfigurationProperty(
                non_filterable_metadata_keys=[
                    "AMAZON_BEDROCK_TEXT",
                    "AMAZON_BEDROCK_METADATA",
                ],
            ),
        )

        # --- Service role: least privilege, scoped to this corpus and index ---
        self.kb_role = iam.Role(
            self, "KnowledgeBaseRole",
            assumed_by=iam.ServicePrincipal(
                "bedrock.amazonaws.com",
                conditions={
                    "StringEquals": {"aws:SourceAccount": self.account},
                    "ArnLike": {
                        "aws:SourceArn": (
                            f"arn:{self.partition}:bedrock:{self.region}:"
                            f"{self.account}:knowledge-base/*"
                        ),
                    },
                },
            ),
            # Inline so the permissions exist before the Knowledge Base is
            # created (Bedrock validates access at creation time).
            inline_policies={
                "KnowledgeBaseAccess": iam.PolicyDocument(
                    statements=[
                        iam.PolicyStatement(
                            sid="InvokeEmbeddingModel",
                            actions=["bedrock:InvokeModel"],
                            resources=[embedding_model_arn],
                        ),
                        # Matches the policy AWS documents for S3 data sources:
                        # ListBucket on the bucket (no prefix condition, which
                        # Bedrock's listing calls are not documented to satisfy),
                        # restricted to this account. Reads stay limited to the
                        # corpus prefix, the only prefix the data source includes.
                        iam.PolicyStatement(
                            sid="ListCorpusBucket",
                            actions=["s3:ListBucket"],
                            resources=[documents_bucket.bucket_arn],
                            conditions={"StringEquals": {"aws:ResourceAccount": self.account}},
                        ),
                        iam.PolicyStatement(
                            sid="ReadCorpus",
                            actions=["s3:GetObject"],
                            resources=[documents_bucket.arn_for_objects(f"{CORPUS_PREFIX}*")],
                            conditions={"StringEquals": {"aws:ResourceAccount": self.account}},
                        ),
                        iam.PolicyStatement(
                            sid="S3VectorsReadWrite",
                            actions=[
                                "s3vectors:PutVectors",
                                "s3vectors:GetVectors",
                                "s3vectors:DeleteVectors",
                                "s3vectors:QueryVectors",
                                "s3vectors:GetIndex",
                            ],
                            resources=[self.vector_index.attr_index_arn],
                        ),
                        # --- Aurora knowledge base ---
                        iam.PolicyStatement(
                            sid="AuroraDescribeCluster",
                            actions=["rds:DescribeDBClusters"],
                            resources=[cluster_arn],
                        ),
                        iam.PolicyStatement(
                            sid="AuroraDataApi",
                            actions=[
                                "rds-data:ExecuteStatement",
                                "rds-data:BatchExecuteStatement",
                            ],
                            resources=[cluster_arn],
                        ),
                        iam.PolicyStatement(
                            sid="BedrockUserSecret",
                            actions=["secretsmanager:GetSecretValue"],
                            resources=[bedrock_user_secret.secret_arn],
                        ),
                        iam.PolicyStatement(
                            sid="ListMultimodalBucket",
                            actions=["s3:ListBucket"],
                            resources=[self.multimodal_bucket.bucket_arn],
                            conditions={"StringEquals": {"aws:ResourceAccount": self.account}},
                        ),
                        iam.PolicyStatement(
                            sid="ReadWriteMultimodalObjects",
                            actions=["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
                            resources=[self.multimodal_bucket.arn_for_objects("*")],
                            conditions={"StringEquals": {"aws:ResourceAccount": self.account}},
                        ),
                        *self._parser_statements(),
                    ],
                ),
            },
        )

        # --- Knowledge Base: storage type is explicit, never inferred ---
        self.knowledge_base = bedrock.CfnKnowledgeBase(
            self, "ContractsKnowledgeBase",
            name="factor-contracts",
            description="Synthetic contract corpus for Factor due diligence (S3 Vectors).",
            role_arn=self.kb_role.role_arn,
            knowledge_base_configuration=bedrock.CfnKnowledgeBase.KnowledgeBaseConfigurationProperty(
                type="VECTOR",
                vector_knowledge_base_configuration=(
                    bedrock.CfnKnowledgeBase.VectorKnowledgeBaseConfigurationProperty(
                        embedding_model_arn=embedding_model_arn,
                        embedding_model_configuration=(
                            bedrock.CfnKnowledgeBase.EmbeddingModelConfigurationProperty(
                                bedrock_embedding_model_configuration=(
                                    bedrock.CfnKnowledgeBase.BedrockEmbeddingModelConfigurationProperty(
                                        dimensions=settings.embedding_dimension,
                                    )
                                ),
                            )
                        ),
                    )
                ),
            ),
            storage_configuration=bedrock.CfnKnowledgeBase.StorageConfigurationProperty(
                type=S3_VECTORS,
                s3_vectors_configuration=bedrock.CfnKnowledgeBase.S3VectorsConfigurationProperty(
                    vector_bucket_arn=self.vector_bucket.attr_vector_bucket_arn,
                    index_arn=self.vector_index.attr_index_arn,
                ),
            ),
        )
        self.knowledge_base.node.add_dependency(self.kb_role)

        # --- Data source: the corpus prefix, default parser (no BDA charge) ---
        self.data_source = bedrock.CfnDataSource(
            self, "CorpusDataSource",
            name="factor-contract-corpus",
            knowledge_base_id=self.knowledge_base.attr_knowledge_base_id,
            data_source_configuration=bedrock.CfnDataSource.DataSourceConfigurationProperty(
                type="S3",
                s3_configuration=bedrock.CfnDataSource.S3DataSourceConfigurationProperty(
                    bucket_arn=documents_bucket.bucket_arn,
                    inclusion_prefixes=[CORPUS_PREFIX],
                ),
            ),
            vector_ingestion_configuration=bedrock.CfnDataSource.VectorIngestionConfigurationProperty(
                chunking_configuration=bedrock.CfnDataSource.ChunkingConfigurationProperty(
                    chunking_strategy="FIXED_SIZE",
                    fixed_size_chunking_configuration=(
                        bedrock.CfnDataSource.FixedSizeChunkingConfigurationProperty(
                            max_tokens=512,
                            overlap_percentage=15,
                        )
                    ),
                ),
            ),
        )

        # --- Aurora knowledge base: pgvector store, multimodal embeddings input ---
        self.aurora_knowledge_base = bedrock.CfnKnowledgeBase(
            self, "AuroraContractsKnowledgeBase",
            name="factor-contracts-aurora",
            description=(
                "Synthetic contract corpus for Factor due diligence "
                "(Aurora pgvector, hierarchical chunks, image content)."
            ),
            role_arn=self.kb_role.role_arn,
            knowledge_base_configuration=bedrock.CfnKnowledgeBase.KnowledgeBaseConfigurationProperty(
                type="VECTOR",
                vector_knowledge_base_configuration=(
                    bedrock.CfnKnowledgeBase.VectorKnowledgeBaseConfigurationProperty(
                        embedding_model_arn=embedding_model_arn,
                        embedding_model_configuration=(
                            bedrock.CfnKnowledgeBase.EmbeddingModelConfigurationProperty(
                                bedrock_embedding_model_configuration=(
                                    bedrock.CfnKnowledgeBase.BedrockEmbeddingModelConfigurationProperty(
                                        dimensions=settings.embedding_dimension,
                                        embedding_data_type=settings.embedding_data_type,
                                    )
                                ),
                            )
                        ),
                        supplemental_data_storage_configuration=(
                            bedrock.CfnKnowledgeBase.SupplementalDataStorageConfigurationProperty(
                                supplemental_data_storage_locations=[
                                    bedrock.CfnKnowledgeBase.SupplementalDataStorageLocationProperty(
                                        supplemental_data_storage_location_type="S3",
                                        s3_location=bedrock.CfnKnowledgeBase.S3LocationProperty(
                                            uri=f"s3://{self.multimodal_bucket.bucket_name}",
                                        ),
                                    ),
                                ],
                            )
                        ),
                    )
                ),
            ),
            storage_configuration=bedrock.CfnKnowledgeBase.StorageConfigurationProperty(
                type=RDS,
                rds_configuration=bedrock.CfnKnowledgeBase.RdsConfigurationProperty(
                    resource_arn=cluster_arn,
                    credentials_secret_arn=bedrock_user_secret.secret_arn,
                    database_name=settings.aurora_database_name,
                    table_name=settings.aurora_table_name,
                    field_mapping=bedrock.CfnKnowledgeBase.RdsFieldMappingProperty(**AURORA_FIELDS),
                ),
            ),
        )
        self.aurora_knowledge_base.node.add_dependency(self.kb_role)

        # --- Aurora data source: hierarchical chunks, multimodal parser ---
        # Chunking cannot be changed after the data source is created.
        self.aurora_data_source = bedrock.CfnDataSource(
            self, "AuroraCorpusDataSource",
            name="factor-contract-corpus-aurora",
            knowledge_base_id=self.aurora_knowledge_base.attr_knowledge_base_id,
            data_source_configuration=bedrock.CfnDataSource.DataSourceConfigurationProperty(
                type="S3",
                s3_configuration=bedrock.CfnDataSource.S3DataSourceConfigurationProperty(
                    bucket_arn=documents_bucket.bucket_arn,
                    inclusion_prefixes=[CORPUS_PREFIX],
                ),
            ),
            vector_ingestion_configuration=bedrock.CfnDataSource.VectorIngestionConfigurationProperty(
                chunking_configuration=bedrock.CfnDataSource.ChunkingConfigurationProperty(
                    chunking_strategy="HIERARCHICAL",
                    hierarchical_chunking_configuration=(
                        bedrock.CfnDataSource.HierarchicalChunkingConfigurationProperty(
                            # First level is the parent, second is the child.
                            level_configurations=[
                                bedrock.CfnDataSource.HierarchicalChunkingLevelConfigurationProperty(
                                    max_tokens=settings.parent_chunk_tokens,
                                ),
                                bedrock.CfnDataSource.HierarchicalChunkingLevelConfigurationProperty(
                                    max_tokens=settings.child_chunk_tokens,
                                ),
                            ],
                            overlap_tokens=settings.chunk_overlap_tokens,
                        )
                    ),
                ),
                # Never omitted: the default parser reads text only and skips images.
                parsing_configuration=self._parsing_configuration(),
            ),
        )

        # --- Which knowledge base the rest of the application uses ---
        by_name = {
            "s3vectors": (self.knowledge_base, self.data_source),
            "aurora": (self.aurora_knowledge_base, self.aurora_data_source),
        }
        self.s3_vectors_knowledge_base = self.knowledge_base
        self.s3_vectors_data_source = self.data_source
        self.knowledge_base, self.data_source = by_name[settings.active_knowledge_base]

        # Export both IDs and ARNs whichever is active. CDK only exports a value
        # while another stack references it, so without this, switching would
        # remove an export the other stacks still import and the deploy would fail.
        for kb, _ in by_name.values():
            self.export_value(kb.attr_knowledge_base_id)
            self.export_value(kb.attr_knowledge_base_arn)

        cdk.CfnOutput(self, "ActiveKnowledgeBase", value=settings.active_knowledge_base)
        cdk.CfnOutput(
            self, "ActiveKnowledgeBaseId", value=self.knowledge_base.attr_knowledge_base_id,
        )
        cdk.CfnOutput(self, "ActiveDataSourceId", value=self.data_source.attr_data_source_id)
        cdk.CfnOutput(
            self, "KnowledgeBaseId",
            value=self.s3_vectors_knowledge_base.attr_knowledge_base_id,
        )
        cdk.CfnOutput(
            self, "DataSourceId", value=self.s3_vectors_data_source.attr_data_source_id,
        )
        cdk.CfnOutput(
            self, "AuroraKnowledgeBaseId",
            value=self.aurora_knowledge_base.attr_knowledge_base_id,
        )
        cdk.CfnOutput(
            self, "AuroraDataSourceId", value=self.aurora_data_source.attr_data_source_id,
        )
        cdk.CfnOutput(self, "MultimodalBucketName", value=self.multimodal_bucket.bucket_name)
        cdk.CfnOutput(self, "VectorIndexArn", value=self.vector_index.attr_index_arn)
        cdk.CfnOutput(
            self, "CorpusLocation",
            value=f"s3://{documents_bucket.bucket_name}/{CORPUS_PREFIX}",
        )

    # ------------------------------------------------------------------ parsing

    def _parsing_model_arn(self) -> str:
        """ARN of the parsing model: an inference profile or a foundation model."""
        settings = self.settings
        if settings.parsing_model_is_inference_profile:
            return (
                f"arn:{self.partition}:bedrock:{self.region}:{self.account}:"
                f"inference-profile/{settings.parsing_model_id}"
            )
        return (
            f"arn:{self.partition}:bedrock:{self.region}::foundation-model/"
            f"{settings.parsing_model_id}"
        )

    def _parsing_configuration(self) -> bedrock.CfnDataSource.ParsingConfigurationProperty:
        settings = self.settings
        if settings.parsing_strategy == "BEDROCK_DATA_AUTOMATION":
            return bedrock.CfnDataSource.ParsingConfigurationProperty(
                parsing_strategy="BEDROCK_DATA_AUTOMATION",
                bedrock_data_automation_configuration=(
                    bedrock.CfnDataSource.BedrockDataAutomationConfigurationProperty(
                        parsing_modality="MULTIMODAL",
                    )
                ),
            )
        return bedrock.CfnDataSource.ParsingConfigurationProperty(
            parsing_strategy="BEDROCK_FOUNDATION_MODEL",
            bedrock_foundation_model_configuration=(
                bedrock.CfnDataSource.BedrockFoundationModelConfigurationProperty(
                    model_arn=self._parsing_model_arn(),
                    parsing_modality="MULTIMODAL",
                )
            ),
        )

    def _parser_statements(self) -> list[iam.PolicyStatement]:
        """Permissions for the configured parser only."""
        settings = self.settings
        if settings.parsing_strategy == "BEDROCK_DATA_AUTOMATION":
            return [
                iam.PolicyStatement(
                    sid="DataAutomationParser",
                    actions=[
                        "bedrock:InvokeDataAutomationAsync",
                        "bedrock:GetDataAutomationStatus",
                    ],
                    resources=[
                        f"arn:{self.partition}:bedrock:{self.region}:aws:"
                        "data-automation-project/public-default",
                        f"arn:{self.partition}:bedrock:*:{self.account}:"
                        "data-automation-profile/*",
                        f"arn:{self.partition}:bedrock:{self.region}:{self.account}:"
                        "data-automation-invocation/*",
                    ],
                ),
            ]

        # An inference profile routes to the same model in other Regions, so the
        # foundation-model ARN's Region is a wildcard, but the model is not.
        resources = [
            f"arn:{self.partition}:bedrock:*::foundation-model/"
            f"{settings.parsing_base_model_id}*",
        ]
        if settings.parsing_model_is_inference_profile:
            resources.append(self._parsing_model_arn())
        return [
            iam.PolicyStatement(
                sid="InvokeParsingModel",
                actions=["bedrock:InvokeModel"],
                resources=resources,
            ),
        ]
