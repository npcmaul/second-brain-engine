"""Add bi-temporal file metadata columns and FTS5 metadata_text column."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision: str = "003_bitemporal_metadata"
down_revision: str | None = "002_remove_proposals"
branch_labels: None = None
depends_on: None = None


def _file_columns() -> set[str]:
    bind = op.get_bind()
    rows = bind.execute(sa.text("PRAGMA table_info(files)")).fetchall()
    return {str(row[1]) for row in rows}


def _recreate_fts_table(*, include_metadata: bool) -> None:
    op.execute("DROP TABLE IF EXISTS blocks_fts")
    if include_metadata:
        op.execute(
            """
            CREATE VIRTUAL TABLE blocks_fts USING fts5(
                block_key UNINDEXED,
                vault_path UNINDEXED,
                section_path,
                heading,
                content,
                tags,
                metadata_text
            )
            """
        )
        op.execute(
            """
            INSERT INTO blocks_fts (
                block_key, vault_path, section_path, heading, content, tags, metadata_text
            )
            SELECT block_key, vault_path, section_path, COALESCE(heading, ''), content, tags, ''
            FROM blocks
            """
        )
        return

    op.execute(
        """
        CREATE VIRTUAL TABLE blocks_fts USING fts5(
            block_key UNINDEXED,
            vault_path UNINDEXED,
            section_path,
            heading,
            content,
            tags
        )
        """
    )
    op.execute(
        """
        INSERT INTO blocks_fts (
            block_key, vault_path, section_path, heading, content, tags
        )
        SELECT block_key, vault_path, section_path, COALESCE(heading, ''), content, tags
        FROM blocks
        """
    )


def upgrade() -> None:
    existing = _file_columns()
    if "note_status" not in existing:
        op.add_column("files", sa.Column("note_status", sa.Text(), nullable=True))
    if "note_updated" not in existing:
        op.add_column("files", sa.Column("note_updated", sa.Text(), nullable=True))
    _recreate_fts_table(include_metadata=True)


def downgrade() -> None:
    _recreate_fts_table(include_metadata=False)
    existing = _file_columns()
    with op.batch_alter_table("files") as batch_op:
        if "note_updated" in existing:
            batch_op.drop_column("note_updated")
        if "note_status" in existing:
            batch_op.drop_column("note_status")
