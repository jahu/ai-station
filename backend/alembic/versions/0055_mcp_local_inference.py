"""Bind strict local MCP identities to the station's inference registry."""

import sqlalchemy as sa
from alembic import op

revision = "0055"
down_revision = "0054"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "mcp_local_inference_policies",
        sa.Column(
            "credential_id",
            sa.String(36),
            sa.ForeignKey("mcp_credentials.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("endpoint_id", sa.String(36), sa.ForeignKey("inference_endpoints.id"), nullable=False),
    )
    op.create_index(
        "ix_mcp_local_inference_policies_endpoint_id",
        "mcp_local_inference_policies",
        ["endpoint_id"],
    )


def downgrade():
    # A downgrade must not turn a strict credential into an unrestricted one.
    op.execute(
        sa.text(
            "UPDATE mcp_credentials SET revoked_at = CURRENT_TIMESTAMP "
            "WHERE revoked_at IS NULL AND id IN (SELECT credential_id FROM mcp_local_inference_policies)"
        )
    )
    op.drop_table("mcp_local_inference_policies")
