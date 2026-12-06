"""Track private inference workload occupancy in the shared station database."""

import sqlalchemy as sa
from alembic import op

revision = "0054"
down_revision = "0053"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "inference_requests",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("credential_id", sa.String(36), sa.ForeignKey("mcp_credentials.id"), nullable=False),
        sa.Column("credential_revision", sa.DateTime(timezone=True), nullable=False),
        sa.Column("endpoint_id", sa.String(36), sa.ForeignKey("inference_endpoints.id"), nullable=False),
        sa.Column("endpoint_revision", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("runtime_id", sa.String(36), sa.ForeignKey("runtime_instances.id")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("error_code", sa.String(64)),
        sa.Column("statistics", sa.JSON(), nullable=False),
        sa.CheckConstraint(
            "state IN ('queued', 'active', 'draining', 'succeeded', 'failed', 'canceled')",
            name="ck_inference_request_state",
        ),
    )
    op.create_index(
        "ix_inference_requests_credential_created", "inference_requests", ["credential_id", "created_at"]
    )
    op.create_index("ix_inference_requests_endpoint_state", "inference_requests", ["endpoint_id", "state"])
    op.create_index("ix_inference_requests_runtime_state", "inference_requests", ["runtime_id", "state"])
    active = sa.text("state IN ('active', 'draining') AND runtime_id IS NOT NULL")
    op.create_index(
        "uq_inference_requests_active_runtime",
        "inference_requests",
        ["runtime_id"],
        unique=True,
        sqlite_where=active,
        postgresql_where=active,
    )


def downgrade():
    op.drop_table("inference_requests")
