"""Record the integration that submitted a conversation or accepted operation."""

import sqlalchemy as sa
from alembic import op

revision = "0050"
down_revision = "0049"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_context().dialect.name == "sqlite":
        op.execute(
            "ALTER TABLE conversations ADD COLUMN mcp_integration_id VARCHAR(36) REFERENCES mcp_credentials (id)"
        )
    else:
        op.add_column(
            "conversations",
            sa.Column("mcp_integration_id", sa.String(36), sa.ForeignKey("mcp_credentials.id")),
        )
    op.create_index("ix_conversations_mcp_integration_id", "conversations", ["mcp_integration_id"])
    op.create_table(
        "mcp_operations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("integration_id", sa.String(36), sa.ForeignKey("mcp_credentials.id"), nullable=False),
        sa.Column("key_hash", sa.String(64), nullable=True),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("tool", sa.String(60), nullable=False),
        sa.Column("task_id", sa.String(36), sa.ForeignKey("tasks.id"), nullable=False),
        sa.Column("run_id", sa.String(36), sa.ForeignKey("runs.id"), nullable=False, unique=True),
        sa.Column("conversation_id", sa.String(36), sa.ForeignKey("conversations.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("integration_id", "key_hash", name="uq_mcp_operation_key"),
    )
    op.create_table(
        "mcp_mutation_receipts",
        sa.Column("integration_id", sa.String(36), sa.ForeignKey("mcp_credentials.id"), primary_key=True),
        sa.Column("key_hash", sa.String(64), primary_key=True),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("entity_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )


def downgrade():
    op.drop_table("mcp_mutation_receipts")
    op.drop_table("mcp_operations")
    op.drop_index("ix_conversations_mcp_integration_id", table_name="conversations")
    op.drop_column("conversations", "mcp_integration_id")
