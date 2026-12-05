"""Save the originating integration label with its conversation."""

import sqlalchemy as sa
from alembic import op

revision = "0052"
down_revision = "0051"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("conversations", sa.Column("mcp_integration_name", sa.String(100), nullable=True))
    conversations = sa.table(
        "conversations",
        sa.column("mcp_integration_id"),
        sa.column("owner_id"),
        sa.column("mcp_integration_name"),
    )
    credentials = sa.table("mcp_credentials", sa.column("id"), sa.column("owner_id"), sa.column("name"))
    label = (
        sa.select(credentials.c.name)
        .where(
            credentials.c.id == conversations.c.mcp_integration_id,
            credentials.c.owner_id.is_not_distinct_from(conversations.c.owner_id),
        )
        .scalar_subquery()
    )
    op.execute(
        conversations.update()
        .where(conversations.c.mcp_integration_id.is_not(None))
        .values(mcp_integration_name=label)
    )


def downgrade():
    op.drop_column("conversations", "mcp_integration_name")
