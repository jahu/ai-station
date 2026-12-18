"""Index conversation, task and child lookups for the scoped chat projection."""

from alembic import op

revision = "0056"
down_revision = "0055"
branch_labels = None
depends_on = None

_INDEXES = (
    ("runs", "ix_runs_parent_owner", ("parent_run_id", "owner_id")),
    ("runs", "ix_runs_conversation_owner_created", ("conversation_id", "owner_id", "created_at")),
    ("runs", "ix_runs_task_owner_created", ("task_id", "owner_id", "created_at")),
    ("runs", "ix_runs_executor_owner_created", ("executor_type", "owner_id", "created_at")),
    ("artifacts", "ix_artifacts_run_owner", ("run_id", "owner_id")),
)


def upgrade():
    for table, name, columns in _INDEXES:
        op.create_index(name, table, list(columns))


def downgrade():
    for table, name, _ in reversed(_INDEXES):
        op.drop_index(name, table_name=table)
