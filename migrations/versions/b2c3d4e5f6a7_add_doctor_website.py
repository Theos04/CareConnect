"""Add doctor_website table

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
Create Date: 2026-12-21 11:10:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision      = 'b2c3d4e5f6a7'
down_revision = 'a1b2c3d4e5f6'
branch_labels = None
depends_on    = None


def upgrade():
    op.create_table(
        'doctor_website',
        sa.Column('id',                 sa.Integer(),     nullable=False),
        sa.Column('doctor_id',          sa.Integer(),     nullable=False),
        sa.Column('slug',               sa.String(100),   nullable=False),
        sa.Column('template_name',      sa.String(40),    nullable=False, server_default='classic_clinical'),
        sa.Column('accent_color',       sa.String(20),    nullable=False, server_default='#0f766e'),
        sa.Column('is_published',       sa.Boolean(),     nullable=False, server_default='1'),
        sa.Column('full_name',          sa.String(120),   nullable=False),
        sa.Column('credentials',        sa.String(120),   nullable=True),
        sa.Column('specialty',          sa.String(120),   nullable=False),
        sa.Column('clinic_name',        sa.String(160),   nullable=True),
        sa.Column('tagline',            sa.String(220),   nullable=True),
        sa.Column('photo_url',          sa.String(500),   nullable=True),
        sa.Column('experience_years',   sa.Integer(),     nullable=True),
        sa.Column('languages',          sa.String(220),   nullable=True),
        sa.Column('bio',                sa.Text(),        nullable=True),
        sa.Column('education',          sa.Text(),        nullable=True),
        sa.Column('certifications',     sa.Text(),        nullable=True),
        sa.Column('services',           sa.Text(),        nullable=True),
        sa.Column('conditions_treated', sa.Text(),        nullable=True),
        sa.Column('insurance_accepted', sa.Text(),        nullable=True),
        sa.Column('phone',              sa.String(60),    nullable=True),
        sa.Column('email',              sa.String(120),   nullable=True),
        sa.Column('address',            sa.String(250),   nullable=True),
        sa.Column('city',               sa.String(120),   nullable=True),
        sa.Column('clinic_hours',       sa.Text(),        nullable=True),
        sa.Column('consultation_fee',   sa.String(60),    nullable=True),
        sa.Column('booking_url',        sa.String(500),   nullable=True),
        sa.Column('social_linkedin',    sa.String(300),   nullable=True),
        sa.Column('social_twitter',     sa.String(300),   nullable=True),
        sa.Column('testimonials',       sa.Text(),        nullable=True),
        sa.Column('created_at',         sa.DateTime(),    nullable=False),
        sa.Column('updated_at',         sa.DateTime(),    nullable=False),
        sa.ForeignKeyConstraint(['doctor_id'], ['user.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('doctor_id'),
        sa.UniqueConstraint('slug'),
    )
    op.create_index('ix_doctor_website_slug', 'doctor_website', ['slug'])


def downgrade():
    op.drop_index('ix_doctor_website_slug', table_name='doctor_website')
    op.drop_table('doctor_website')
