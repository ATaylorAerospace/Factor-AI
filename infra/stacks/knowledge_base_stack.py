"""Knowledge Base stack — managed Bedrock RAG over the contract corpus.

Pipeline: S3 corpus prefix -> Bedrock Knowledge Base (default parser, Titan
Text Embeddings V2) -> Amazon S3 Vectors index.

The vector store is S3 Vectors, stated explicitly. No OpenSearch resource is
created here, and ``enforce_s3_vectors_only`` (see guards.py) raises before
synthesis if one is ever added anywhere in the app.
"""

from constructs import Construct
import aws_cdk as cdk
from aws_cdk import (
    aws_bedrock as bedrock,
    aws_iam as iam,
    aws_s3vectors as s3vectors,
)

from stacks.guards import ALLOWED_VECTOR_STORE

CORPUS_PREFIX = "corpus/"
EMBEDDING_MODEL_ID = "amazon.titan-embed-text-v2:0"
EMBEDDING_DIMENSION = 1024
INDEX_NAME = "factor-contracts"


class KnowledgeBaseStack(cdk.Stack):
    """Bedrock Knowledge Base backed by S3 Vectors for the contract corpus."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        storage_stack,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        documents_bucket = storage_stack.documents_bucket
        embedding_model_arn = (
            f"arn:{self.partition}:bedrock:{self.region}::foundation-model/{EMBEDDING_MODEL_ID}"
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
            dimension=EMBEDDING_DIMENSION,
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
                                        dimensions=EMBEDDING_DIMENSION,
                                    )
                                ),
                            )
                        ),
                    )
                ),
            ),
            storage_configuration=bedrock.CfnKnowledgeBase.StorageConfigurationProperty(
                type=ALLOWED_VECTOR_STORE,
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

        cdk.CfnOutput(self, "KnowledgeBaseId", value=self.knowledge_base.attr_knowledge_base_id)
        cdk.CfnOutput(self, "DataSourceId", value=self.data_source.attr_data_source_id)
        cdk.CfnOutput(self, "VectorStoreType", value=ALLOWED_VECTOR_STORE)
        cdk.CfnOutput(self, "VectorIndexArn", value=self.vector_index.attr_index_arn)
        cdk.CfnOutput(
            self, "CorpusLocation",
            value=f"s3://{documents_bucket.bucket_name}/{CORPUS_PREFIX}",
        )
