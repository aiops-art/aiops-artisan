"""governance: audit fields, config_versions, audit append-only

Revision ID: b5c1d2e3f4a5
Revises: acb4c8c2c65c
Create Date: 2026-12-25 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'b5c1d2e3f4a5'
down_revision: Union[str, Sequence[str], None] = 'acb4c8c2c65c'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    # audit_logs governance fields
    with op.batch_alter_table('audit_logs') as batch:
        batch.add_column(sa.Column('role', sa.String(length=32), nullable=False, server_default=''))
        batch.add_column(sa.Column('source_ip', sa.String(length=64), nullable=False, server_default=''))
        batch.add_column(sa.Column('request_id', sa.String(length=64), nullable=False, server_default=''))
        batch.add_column(sa.Column('result', sa.String(length=32), nullable=False, server_default='ok'))
        batch.add_column(sa.Column('before_json', sa.Text(), nullable=False, server_default=''))
        batch.add_column(sa.Column('after_json', sa.Text(), nullable=False, server_default=''))
        batch.create_index('ix_audit_logs_request_id', ['request_id'], unique=False)
        batch.create_index('ix_audit_logs_created_at', ['created_at'], unique=False)

    op.create_table('config_versions',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(length=64), nullable=False),
        sa.Column('resource_id', sa.String(length=128), nullable=False, server_default=''),
        sa.Column('version', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('action', sa.String(length=32), nullable=False, server_default='update'),
        sa.Column('actor', sa.String(length=128), nullable=False, server_default='system'),
        sa.Column('reason', sa.String(length=255), nullable=False, server_default=''),
        sa.Column('ticket', sa.String(length=128), nullable=False, server_default=''),
        sa.Column('before_text', sa.Text(), nullable=False, server_default=''),
        sa.Column('after_text', sa.Text(), nullable=False, server_default=''),
        sa.Column('diff_text', sa.Text(), nullable=False, server_default=''),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_config_versions_id'), 'config_versions', ['id'], unique=False)
    op.create_index(op.f('ix_config_versions_kind'), 'config_versions', ['kind'], unique=False)
    op.create_index(op.f('ix_config_versions_resource_id'), 'config_versions', ['resource_id'], unique=False)
    op.create_index('ix_config_versions_kind_res_ver', 'config_versions', ['kind', 'resource_id', 'version'], unique=False)

    # PG append-only guard for audit_logs: block UPDATE always; block DELETE unless retention prune GUC is set.
    if bind.dialect.name == 'postgresql':
        op.execute("""
        CREATE OR REPLACE FUNCTION prevent_audit_logs_mutation() RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                RAISE EXCEPTION 'audit_logs is append-only: UPDATE forbidden';
            END IF;
            IF TG_OP = 'DELETE' THEN
                IF current_setting('aiops.retention_prune', true) = 'on' THEN
                    RETURN OLD;
                END IF;
                RAISE EXCEPTION 'audit_logs is append-only: DELETE forbidden (set aiops.retention_prune=on for retention)';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
        """)
        op.execute("DROP TRIGGER IF EXISTS trg_audit_logs_append_only ON audit_logs;")
        op.execute("""
        CREATE TRIGGER trg_audit_logs_append_only
        BEFORE UPDATE OR DELETE ON audit_logs
        FOR EACH ROW EXECUTE FUNCTION prevent_audit_logs_mutation();
        """)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == 'postgresql':
        op.execute("DROP TRIGGER IF EXISTS trg_audit_logs_append_only ON audit_logs;")
        op.execute("DROP FUNCTION IF EXISTS prevent_audit_logs_mutation();")
    op.drop_index('ix_config_versions_kind_res_ver', table_name='config_versions')
    op.drop_index(op.f('ix_config_versions_resource_id'), table_name='config_versions')
    op.drop_index(op.f('ix_config_versions_kind'), table_name='config_versions')
    op.drop_index(op.f('ix_config_versions_id'), table_name='config_versions')
    op.drop_table('config_versions')
    with op.batch_alter_table('audit_logs') as batch:
        batch.drop_index('ix_audit_logs_created_at')
        batch.drop_index('ix_audit_logs_request_id')
        batch.drop_column('after_json')
        batch.drop_column('before_json')
        batch.drop_column('result')
        batch.drop_column('request_id')
        batch.drop_column('source_ip')
        batch.drop_column('role')
