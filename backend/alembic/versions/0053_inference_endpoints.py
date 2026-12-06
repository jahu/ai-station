"""Add revisioned managed inference aliases and scoped integration grants."""

import sqlalchemy as sa
from alembic import op

revision = "0053"
down_revision = "0052"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "inference_endpoints",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("alias", sa.String(100), nullable=False, unique=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column(
            "model_definition_id", sa.String(36), sa.ForeignKey("model_definitions.id"), nullable=False
        ),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("configuration", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "ix_inference_endpoints_model_definition_id", "inference_endpoints", ["model_definition_id"]
    )
    op.create_table(
        "inference_alias_grants",
        sa.Column(
            "credential_id",
            sa.String(36),
            sa.ForeignKey("mcp_credentials.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("endpoint_id", sa.String(36), sa.ForeignKey("inference_endpoints.id"), primary_key=True),
    )
    op.create_index("ix_inference_alias_grants_endpoint_id", "inference_alias_grants", ["endpoint_id"])


def downgrade():
    op.drop_table("inference_alias_grants")
    op.execute(sa.text("DELETE FROM mcp_credentials WHERE profile = 'inference'"))
    op.drop_table("inference_endpoints")
