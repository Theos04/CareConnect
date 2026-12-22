"""Add medicine catalog table and FTS5 search index

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
Create Date: 2026-12-21 11:30:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision      = 'c3d4e5f6a7b8'
down_revision = 'b2c3d4e5f6a7'
branch_labels = None
depends_on    = None


def upgrade():
    op.create_table(
        'medicine',
        sa.Column('id',                    sa.Integer(),     nullable=False),
        sa.Column('name',                  sa.String(255),   nullable=False),
        sa.Column('price',                 sa.Float(),       nullable=True),
        sa.Column('is_discontinued',       sa.Boolean(),     nullable=False, server_default='0'),
        sa.Column('manufacturer_name',     sa.String(255),   nullable=True),
        sa.Column('medicine_type',         sa.String(60),    nullable=True),
        sa.Column('pack_size_label',       sa.String(150),   nullable=True),
        sa.Column('short_composition1',    sa.String(255),   nullable=True),
        sa.Column('short_composition2',    sa.String(255),   nullable=True),
        sa.Column('composition',           sa.String(520),   nullable=True),
        sa.Column('dosage_form',           sa.String(60),    nullable=True),
        sa.Column('strength',              sa.String(120),   nullable=True),
        sa.Column('category',              sa.String(80),    nullable=True),
        sa.Column('prescription_required', sa.Boolean(),     nullable=False, server_default='1'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_med_name',            'medicine', ['name'])
    op.create_index('ix_med_composition',     'medicine', ['composition'])
    op.create_index('ix_med_manufacturer',    'medicine', ['manufacturer_name'])
    op.create_index('ix_med_category_active', 'medicine', ['category', 'is_discontinued'])
    op.create_index('ix_med_dosage_form',     'medicine', ['dosage_form'])
    op.create_index('ix_med_price',           'medicine', ['price'])

    bind = op.get_bind()
    if bind.dialect.name == 'sqlite':
        try:
            op.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS medicine_fts USING fts5(
                    name,
                    composition,
                    manufacturer_name,
                    category,
                    content='medicine',
                    content_rowid='id'
                )
                """
            )
        except Exception:
            pass


def downgrade():
    bind = op.get_bind()
    if bind.dialect.name == 'sqlite':
        try:
            op.execute('DROP TABLE IF EXISTS medicine_fts')
        except Exception:
            pass
    op.drop_index('ix_med_price',           table_name='medicine')
    op.drop_index('ix_med_dosage_form',     table_name='medicine')
    op.drop_index('ix_med_category_active', table_name='medicine')
    op.drop_index('ix_med_manufacturer',    table_name='medicine')
    op.drop_index('ix_med_composition',     table_name='medicine')
    op.drop_index('ix_med_name',            table_name='medicine')
    op.drop_table('medicine')
