"""Add clinical suite tables: pharmacy inventory/billing, clinical scribe, clinic settings/invites, IPD

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
Create Date: 2026-12-21 11:56:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision      = 'd4e5f6a7b8c9'
down_revision = 'c3d4e5f6a7b8'
branch_labels = None
depends_on    = None


def upgrade():
    op.create_table(
        'pharmacy_inventory',
        sa.Column('id',             sa.Integer(),     nullable=False),
        sa.Column('owner_id',       sa.Integer(),     nullable=True),
        sa.Column('medicine_id',    sa.Integer(),     nullable=True),
        sa.Column('name',           sa.String(255),   nullable=False),
        sa.Column('composition',    sa.String(320),   nullable=True),
        sa.Column('manufacturer',   sa.String(200),   nullable=True),
        sa.Column('barcode',        sa.String(80),    nullable=True),
        sa.Column('batch_no',       sa.String(60),    nullable=True),
        sa.Column('expiry_date',    sa.Date(),        nullable=True),
        sa.Column('quantity',       sa.Integer(),     nullable=False, server_default='0'),
        sa.Column('reorder_level',  sa.Integer(),     nullable=False, server_default='15'),
        sa.Column('purchase_price', sa.Float(),       nullable=False, server_default='0'),
        sa.Column('mrp',            sa.Float(),       nullable=False, server_default='0'),
        sa.Column('gst_pct',        sa.Float(),       nullable=False, server_default='12'),
        sa.Column('supplier',       sa.String(160),   nullable=True),
        sa.Column('updated_at',     sa.DateTime(),    nullable=True),
        sa.ForeignKeyConstraint(['owner_id'], ['user.id']),
        sa.ForeignKeyConstraint(['medicine_id'], ['medicine.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_phinv_medicine_id', 'pharmacy_inventory', ['medicine_id'])
    op.create_index('ix_phinv_barcode', 'pharmacy_inventory', ['barcode'])
    op.create_index('ix_phinv_expiry', 'pharmacy_inventory', ['expiry_date'])

    op.create_table(
        'pharmacy_invoice',
        sa.Column('id',            sa.Integer(),   nullable=False),
        sa.Column('invoice_no',    sa.String(32),  nullable=False),
        sa.Column('created_by_id', sa.Integer(),   nullable=True),
        sa.Column('patient_name',  sa.String(120), nullable=False),
        sa.Column('patient_phone', sa.String(30),  nullable=True),
        sa.Column('payment_mode',  sa.String(30),  nullable=False, server_default='UPI'),
        sa.Column('items',         sa.JSON(),      nullable=False),
        sa.Column('subtotal',      sa.Float(),     nullable=False, server_default='0'),
        sa.Column('gst_total',     sa.Float(),     nullable=False, server_default='0'),
        sa.Column('grand_total',   sa.Float(),     nullable=False, server_default='0'),
        sa.Column('created_at',    sa.DateTime(),  nullable=False),
        sa.ForeignKeyConstraint(['created_by_id'], ['user.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('invoice_no'),
    )
    op.create_index('ix_phinv_inv_created', 'pharmacy_invoice', ['created_at'])

    op.create_table(
        'note_template',
        sa.Column('id',         sa.Integer(),   nullable=False),
        sa.Column('owner_id',   sa.Integer(),   nullable=True),
        sa.Column('name',       sa.String(120), nullable=False),
        sa.Column('specialty',  sa.String(100), nullable=True),
        sa.Column('sections',   sa.JSON(),      nullable=False),
        sa.Column('is_default', sa.Boolean(),   nullable=False, server_default='0'),
        sa.Column('created_at', sa.DateTime(),  nullable=True),
        sa.ForeignKeyConstraint(['owner_id'], ['user.id']),
        sa.PrimaryKeyConstraint('id'),
    )

    op.create_table(
        'clinical_note',
        sa.Column('id',              sa.Integer(),   nullable=False),
        sa.Column('doctor_id',       sa.Integer(),   nullable=False),
        sa.Column('template_id',     sa.Integer(),   nullable=True),
        sa.Column('patient_name',    sa.String(120), nullable=False),
        sa.Column('patient_email',   sa.String(120), nullable=True),
        sa.Column('language',        sa.String(40),  nullable=False, server_default='en-IN'),
        sa.Column('transcript',      sa.Text(),      nullable=True),
        sa.Column('session_context', sa.Text(),      nullable=True),
        sa.Column('structured_note', sa.JSON(),      nullable=False),
        sa.Column('created_at',      sa.DateTime(),  nullable=False),
        sa.ForeignKeyConstraint(['doctor_id'], ['user.id']),
        sa.ForeignKeyConstraint(['template_id'], ['note_template.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_cnote_doctor_created', 'clinical_note', ['doctor_id', 'created_at'])

    op.create_table(
        'clinic_settings',
        sa.Column('id',                   sa.Integer(),   nullable=False),
        sa.Column('clinic_name',          sa.String(160), nullable=False, server_default='CareConnect Clinic'),
        sa.Column('address',              sa.Text(),      nullable=True),
        sa.Column('pincode',              sa.String(20),  nullable=True),
        sa.Column('rx_edit_window_hours', sa.Integer(),   nullable=False, server_default='12'),
        sa.Column('consultation_fee',     sa.Float(),     nullable=False, server_default='500'),
        sa.Column('payment_provider',     sa.String(40),  nullable=False, server_default='None'),
        sa.Column('payment_connected',    sa.Boolean(),   nullable=False, server_default='0'),
        sa.Column('upi_id',               sa.String(120), nullable=True),
        sa.Column('abdm_enabled',         sa.Boolean(),   nullable=False, server_default='0'),
        sa.Column('google_review_url',    sa.String(300), nullable=True),
        sa.Column('updated_at',           sa.DateTime(),  nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )

    op.create_table(
        'clinic_invite',
        sa.Column('id',            sa.Integer(),   nullable=False),
        sa.Column('email',         sa.String(120), nullable=False),
        sa.Column('name',          sa.String(120), nullable=True),
        sa.Column('role',          sa.String(50),  nullable=False, server_default='Doctor'),
        sa.Column('seat_tier',     sa.String(20),  nullable=False, server_default='Basic'),
        sa.Column('status',        sa.String(20),  nullable=False, server_default='Invited'),
        sa.Column('invited_by_id', sa.Integer(),   nullable=True),
        sa.Column('created_at',    sa.DateTime(),  nullable=False),
        sa.ForeignKeyConstraint(['invited_by_id'], ['user.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_clinic_invite_email', 'clinic_invite', ['email'])

    op.create_table(
        'ipd_admission',
        sa.Column('id',                sa.Integer(),   nullable=False),
        sa.Column('admission_ref',     sa.String(24),  nullable=False),
        sa.Column('doctor_id',         sa.Integer(),   nullable=True),
        sa.Column('patient_name',      sa.String(120), nullable=False),
        sa.Column('patient_email',     sa.String(120), nullable=True),
        sa.Column('ward',              sa.String(60),  nullable=False, server_default='General Ward'),
        sa.Column('bed_no',            sa.String(30),  nullable=False, server_default='G-01'),
        sa.Column('diagnosis',         sa.String(255), nullable=False),
        sa.Column('status',            sa.String(20),  nullable=False, server_default='Admitted'),
        sa.Column('vitals_log',        sa.JSON(),      nullable=False),
        sa.Column('discharge_summary', sa.Text(),      nullable=True),
        sa.Column('total_bill',        sa.Float(),     nullable=False, server_default='0'),
        sa.Column('admitted_at',       sa.DateTime(),  nullable=False),
        sa.Column('discharged_at',     sa.DateTime(),  nullable=True),
        sa.ForeignKeyConstraint(['doctor_id'], ['user.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('admission_ref'),
    )
    op.create_index('ix_ipd_status_admitted', 'ipd_admission', ['status', 'admitted_at'])


def downgrade():
    op.drop_index('ix_ipd_status_admitted', table_name='ipd_admission')
    op.drop_table('ipd_admission')
    op.drop_index('ix_clinic_invite_email', table_name='clinic_invite')
    op.drop_table('clinic_invite')
    op.drop_table('clinic_settings')
    op.drop_index('ix_cnote_doctor_created', table_name='clinical_note')
    op.drop_table('clinical_note')
    op.drop_table('note_template')
    op.drop_index('ix_phinv_inv_created', table_name='pharmacy_invoice')
    op.drop_table('pharmacy_invoice')
    op.drop_index('ix_phinv_expiry', table_name='pharmacy_inventory')
    op.drop_index('ix_phinv_barcode', table_name='pharmacy_inventory')
    op.drop_index('ix_phinv_medicine_id', table_name='pharmacy_inventory')
    op.drop_table('pharmacy_inventory')
