from flask import (
    Flask, render_template, request, redirect, url_for,
    session, flash, g, abort
)
from functools import wraps
import os
import json
import logging
import datetime
import hashlib
import uuid
from logging.handlers import RotatingFileHandler
from dotenv import load_dotenv
from sqlalchemy import inspect, text, or_, and_, func
from models import db, User, FacilityType, DoctorProfile, Prescription, LabOrder, AuditLog
from models import Conversation, Message, Appointment, MedicationReminder, PromResponse
from models import PatientVital
from models import (
    DoctorWebsite, Medicine,
    PharmacyInventory, PharmacyInvoice, PharmacyExpense,
    NoteTemplate, ClinicalNote,
    ClinicSettings, ClinicInvite,
    QuestionnaireAssociation, CustomAttribute, PatientUploadLog,
    IpdAdmission, ContactInquiry, DoctorReview,
)
from urllib.parse import urlencode as _urlencode_app
import csv as _csv_app
import io as _io_app
import re as _re_app
from collections import Counter as _Counter_app
from flask import Response as _Response_app
from fhir_integration import fhir_bp
from authlib.integrations.flask_client import OAuth
from flask_migrate import Migrate
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_wtf import CSRFProtect
from flask_marshmallow import Marshmallow
from marshmallow import fields, validate
from config import get_config

load_dotenv()

app = Flask(__name__)
app.config.from_object(get_config())

# Suppress noisy health probe logs from platform monitors
import logging as _logging
_wz_log = _logging.getLogger('werkzeug')
_wz_log.addFilter(lambda r: not (
    r.getMessage().find('/health') != -1 or
    r.getMessage().find('/upload') != -1
))

# Logging Configuration
if not app.debug:
    if not os.path.exists('logs'):
        os.mkdir('logs')
    file_handler = RotatingFileHandler('logs/careconnect.log', maxBytes=10240, backupCount=10)
    file_handler.setFormatter(logging.Formatter(
        '%(asctime)s %(levelname)s: %(message)s [in %(pathname)s:%(lineno)d]'
    ))
    file_handler.setLevel(logging.INFO)
    app.logger.addHandler(file_handler)
    app.logger.setLevel(logging.INFO)
    app.logger.info('CareConnect startup')

# Extension Initialization
db.init_app(app)

# SQLite hardening for reliable concurrent / real-time writes:
# WAL lets readers see freshly committed rows while another request is writing,
# and busy_timeout prevents transient "database is locked" failures.
from sqlalchemy import event as _sa_event

def _configure_sqlite_connection(dbapi_connection, connection_record):
    try:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute('PRAGMA journal_mode=WAL')
            cursor.execute('PRAGMA synchronous=NORMAL')
            cursor.execute('PRAGMA busy_timeout=15000')
        finally:
            cursor.close()
    except Exception:
        pass


with app.app_context():
    if db.engine.url.get_backend_name() == 'sqlite':
        _sa_event.listen(db.engine, 'connect', _configure_sqlite_connection)

if not app.debug and not os.environ.get('DATABASE_URL'):
    app.logger.warning(
        'DATABASE_URL is not set — using local SQLite database. Configure DATABASE_URL for persistent production storage.'
    )

migrate = Migrate(app, db)
csrf = CSRFProtect(app)
ma = Marshmallow(app)
limiter = Limiter(
    app=app,
    key_func=get_remote_address,
    default_limits=["200 per day", "50 per hour"],
    storage_uri="memory://"
)

# Register blueprints
app.register_blueprint(fhir_bp)
csrf.exempt(fhir_bp)   # FHIR endpoints use Bearer tokens, not CSRF cookies

oauth = OAuth(app)
google = oauth.register(
    name='google',
    client_id=app.config.get('GOOGLE_CLIENT_ID'),
    client_secret=app.config.get('GOOGLE_CLIENT_SECRET'),
    server_metadata_url=app.config.get('GOOGLE_DISCOVERY_URL'),
    client_kwargs={'scope': 'openid email profile'},
)

def _migrate_user_columns():
    """Add new columns to SQLite `user` when the DB already exists."""
    insp = inspect(db.engine)
    if 'user' not in insp.get_table_names():
        return
    cols = {c['name'] for c in insp.get_columns('user')}
    with db.engine.begin() as conn:
        if 'organization' not in cols:
            conn.execute(text('ALTER TABLE user ADD COLUMN organization VARCHAR(120)'))
        if 'onboarding_complete' not in cols:
            conn.execute(text(
                'ALTER TABLE user ADD COLUMN onboarding_complete BOOLEAN NOT NULL DEFAULT 1'
            ))
        if 'phone' not in cols:
            conn.execute(text('ALTER TABLE user ADD COLUMN phone VARCHAR(30)'))


def _migrate_medicine_columns():
    """Add the consumable specification column to an existing `medicine` table."""
    insp = inspect(db.engine)
    if 'medicine' not in insp.get_table_names():
        return
    cols = {c['name'] for c in insp.get_columns('medicine')}
    if 'specification' not in cols:
        with db.engine.begin() as conn:
            conn.execute(text('ALTER TABLE medicine ADD COLUMN specification TEXT'))


def _migrate_pharmacy_columns():
    """Add patient linkage columns to an existing `pharmacy_invoice` table."""
    insp = inspect(db.engine)
    if 'pharmacy_invoice' not in insp.get_table_names():
        return
    cols = {c['name'] for c in insp.get_columns('pharmacy_invoice')}
    with db.engine.begin() as conn:
        if 'patient_id' not in cols:
            conn.execute(text('ALTER TABLE pharmacy_invoice ADD COLUMN patient_id INTEGER'))


def _migrate_doctor_website_columns():
    """Add compliance columns to an existing `doctor_website` table."""
    insp = inspect(db.engine)
    if 'doctor_website' not in insp.get_table_names():
        return
    cols = {c['name'] for c in insp.get_columns('doctor_website')}
    statements = {
        'registration_number': 'ALTER TABLE doctor_website ADD COLUMN registration_number VARCHAR(80)',
        'medical_council': 'ALTER TABLE doctor_website ADD COLUMN medical_council VARCHAR(160)',
        'privacy_policy_url': 'ALTER TABLE doctor_website ADD COLUMN privacy_policy_url VARCHAR(500)',
        'terms_url': 'ALTER TABLE doctor_website ADD COLUMN terms_url VARCHAR(500)',
        'testimonial_consent': (
            'ALTER TABLE doctor_website ADD COLUMN testimonial_consent BOOLEAN NOT NULL DEFAULT 0'
        ),
        'compliance_attested': (
            'ALTER TABLE doctor_website ADD COLUMN compliance_attested BOOLEAN NOT NULL DEFAULT 0'
        ),
        'compliance_attested_at': (
            'ALTER TABLE doctor_website ADD COLUMN compliance_attested_at DATETIME'
        ),
    }
    with db.engine.begin() as conn:
        for col, ddl in statements.items():
            if col not in cols:
                conn.execute(text(ddl))

FACILITY_TYPES = [
    'Anesthesiology Hospital',
    'Ayurvedic Hospital',
    'Cancer Hospital',
    'Cardiology Hospital',
    'Children Hospital',
    'Cosmetic & Plastic Surgery Hospital',
    'Dental Hospital',
    'Dermatology Hospital',
    'ENT Hospital',
    'Gastroenterologist Hospital',
    'General Hospital',
    'Gynecology Hospital',
    'Homeopathy Hospital',
    'Neurology Hospital',
    'Oncology Hospital',
    'Orthopaedic Hospital',
    'Private Hospital',
    'Psychiatric Hospital',
    'Radiology Hospital',
    'Diabetes Hospital',
    'Emergency Hospital',
    'Maternity Hospital',
    'Urology Hospital',
    'Nephrology Hospital',
    'Opthalmology Hospital',
    'Eye Hospital',
    'Rheumatology Hospital',
    'Hematology Hospital',
    'Immunology Hospital',
    'Mental Hospital',
    'Public Hospital',
    'Government Hospital',
    'Veterinary Hospital',
    'Multispeciality Hospital',
    'Cardiac Hospital',
    'Charitable Hospital',
    'Esis Hospital',
    'Pet Clinics',
    'Public Veterinary Hospital',
    'Orthodontic Hospitals',
    'Dental Implants Center',
    'Medical Store',
    '24 Hours Chemists',
]


def _seed_facility_types():
    """Insert facility types once (idempotent)."""
    existing = {r[0] for r in db.session.query(FacilityType.name).all()}
    to_add = [FacilityType(name=n) for n in FACILITY_TYPES if n not in existing]
    if to_add:
        db.session.add_all(to_add)
        db.session.commit()


def _seed_demo_data():
    """Insert sample prescriptions and lab orders for guest demo accounts.
    Idempotent â€” skips if records already exist."""
    if Prescription.query.count() > 0:
        return

    guest_doctor  = User.query.filter_by(email='guest_doctor@careconnect.dev').first()
    guest_patient = User.query.filter_by(email='guest_patient@careconnect.dev').first()
    if not guest_doctor:
        return

    import datetime as _dt
    samples = [
        Prescription(
            doctor_id=guest_doctor.id,
            patient_id=guest_patient.id if guest_patient else None,
            patient_name='John Doe',
            patient_email='john@example.com',
            medication='Amoxicillin 500mg',
            dosage='1 tablet every 8 hours',
            duration='7 days',
            status='Pending',
            created_at=_dt.datetime(2025, 10, 27),
        ),
        Prescription(
            doctor_id=guest_doctor.id,
            patient_name='Priya Singh',
            patient_email='priya@example.com',
            medication='Ibuprofen 400mg',
            dosage='1 tablet as needed',
            duration='5 days',
            status='Filled',
            created_at=_dt.datetime(2025, 10, 26),
        ),
        Prescription(
            doctor_id=guest_doctor.id,
            patient_name='Alex Kim',
            patient_email='alex@example.com',
            medication='Metformin 850mg',
            dosage='1 tablet twice daily',
            duration='30 days',
            status='Completed',
            notes='Monitor blood sugar weekly',
            created_at=_dt.datetime(2025, 10, 20),
        ),
    ]
    db.session.add_all(samples)

    if LabOrder.query.count() == 0:
        labs = [
            LabOrder(order_ref='LAB-1001', doctor_id=guest_doctor.id,
                     patient_name='John Doe',    test='CBC + metabolic panel',
                     priority='Routine', status='Sample received',
                     ordered_at=_dt.datetime(2026, 3, 28)),
            LabOrder(order_ref='LAB-1002', doctor_id=guest_doctor.id,
                     patient_name='Priya Singh', test='HbA1c',
                     priority='Urgent',  status='Processing',
                     ordered_at=_dt.datetime(2026, 3, 29)),
            LabOrder(order_ref='LAB-1003', doctor_id=guest_doctor.id,
                     patient_name='Alex Kim',    test='Lipid profile',
                     priority='Routine', status='Report ready',
                     ordered_at=_dt.datetime(2026, 3, 30)),
        ]
        db.session.add_all(labs)

    db.session.commit()




def _seed_marketplace_consumables():
    """Load the surgical consumables catalogue into the marketplace catalog.

    The catalogue in static/data/marketplace/consumables.json is the source of
    truth (extracted from consumable_surgical.pdf). Items are inserted once and
    identified by catalogue_ref stored in `short_composition2`.
    """
    global _medicine_facets_cache
    path = os.path.join(app.static_folder, 'data', 'marketplace', 'consumables.json')
    if not os.path.exists(path):
        return
    try:
        with open(path, 'r', encoding='utf-8') as f:
            payload = json.load(f)
        items = payload.get('items', []) if isinstance(payload, dict) else []
    except Exception:
        app.logger.exception('Could not read surgical consumables catalogue')
        return
    if not items:
        return
    try:
        if not _medicine_table_has_rows():
            return
        existing_refs = {
            row[0] for row in db.session.execute(
                text("SELECT short_composition2 FROM medicine WHERE short_composition2 LIKE 'SURG-%'")
            ).fetchall()
        }
        has_fts = False
        try:
            db.session.execute(text('SELECT 1 FROM medicine_fts LIMIT 1'))
            has_fts = True
        except Exception:
            db.session.rollback()
    except Exception:
        db.session.rollback()
        return

    added = 0
    try:
        for item in items:
            ref = (item.get('catalogue_ref') or '').strip()
            name = (item.get('name') or '').strip()
            if not ref or not name or ref in existing_refs:
                continue
            spec = (item.get('specification') or '').strip()
            subcategory = (item.get('subcategory') or 'Consumables').strip()
            med = Medicine(
                name=name[:255],
                price=None,
                is_discontinued=False,
                manufacturer_name='Multi-brand supplier',
                medicine_type='consumable',
                pack_size_label='Each',
                short_composition1=subcategory[:255],
                short_composition2=ref,
                composition=(spec or name)[:520],
                dosage_form=subcategory[:60],
                strength='',
                category='Surgical',
                prescription_required=False,
                specification=spec,
            )
            db.session.add(med)
            db.session.flush()
            if has_fts:
                db.session.execute(
                    text(
                        'INSERT INTO medicine_fts(rowid, name, composition, manufacturer_name, category) '
                        'VALUES (:rowid, :name, :composition, :manufacturer_name, :category)'
                    ),
                    {
                        'rowid': med.id,
                        'name': med.name,
                        'composition': spec or name,
                        'manufacturer_name': med.manufacturer_name,
                        'category': med.category,
                    },
                )
            added += 1
        if added:
            db.session.commit()
            _medicine_facets_cache = None
            app.logger.info('Seeded %s surgical consumables into marketplace catalogue', added)
        else:
            db.session.rollback()
    except Exception:
        db.session.rollback()
        app.logger.exception('Failed seeding surgical consumables')


def _instrument_group(name, category_name='', specs=''):
    """Map an IndiaMART instrument listing into a broad marketplace group."""
    text = f'{name} {category_name} {specs}'.lower()
    groups = [
        ('Endoscopy & Laparoscopy', (
            'laparoscop', 'endoscop', 'cystoscop', 'hysteroscop', 'bronchoscop',
            'colonoscop', 'gastroscop', 'resectoscop', 'nephroscop', 'arthroscop',
            'insufflator', 'trocar', 'port closure', 'morcellator', 'endo train',
            'laparoscope', 'telescope',
        )),
        ('Electrosurgery & Cautery', (
            'cautery', 'electrosurg', 'vessel sealing', 'ligasure', 'harmonic',
            'argon plasma', 'radio frequency', 'diathermy', 'return electrode',
            'smoke evacuat', 'bipolar', 'monopolar',
        )),
        ('Sutures & Staplers', (
            'suture', 'stapler', 'staple', 'clip applicator', 'ligating clip',
            'skin staple', 'silk thread', 'polypropylene', 'catgut', 'polyglactin',
        )),
        ('Scissors & Cutters', (
            'scissor', 'shear', 'blade', 'scalpel', 'knife', 'punch', 'rongeur',
            'curette', 'chisel', 'bone drill', 'saw', 'bur', 'trephine',
        )),
        ('Forceps & Clamps', (
            'forceps', 'forcep', 'clamp', 'tenaculum', 'grasper', 'grasping',
            'bulldog', 'babcock', 'kocher', 'mosquito', 'artery', 'sponge',
            'dressing', 'towel', 'cheatle', 'backhaus', 'mixter', 'alligator',
        )),
        ('Retractors & Specula', (
            'retractor', 'retract', 'speculum', 'specula', 'elevator', 'dilator',
            'bougie', 'sounding', 'distractor',
        )),
        ('Needles, Biopsy & Diagnostics', (
            'biopsy', 'needle', 'aspiration', 'cytology', 'probe', 'trocar',
            'introducer sheath', 'diagnostic sheath', 'catheter', 'cannula',
            'guidewire', 'guide wire',
        )),
        ('Orthopaedic & Neuro', (
            'ortho', 'bone', 'neuro', 'craniotome', 'knee', 'hip', 'spine',
            'laminectomy', 'kerrison', 'pituitary', 'vertebro',
        )),
        ('Dental & ENT', (
            'dental', ' ent ', 'aural', 'nasal', 'laryngo', 'sinus', 'otoscope',
        )),
    ]
    for label, keywords in groups:
        if any(k in text for k in keywords):
            return label
    return 'Theatre Equipment & Other Instruments'


def _seed_marketplace_instruments():
    """Load scraped IndiaMART surgical instruments into the marketplace catalog."""
    global _medicine_facets_cache
    path = os.path.join(app.static_folder, 'data', 'marketplace', 'indiamart_instruments.json')
    if not os.path.exists(path):
        return
    try:
        with open(path, 'r', encoding='utf-8') as f:
            payload = json.load(f)
        products = payload.get('products', []) if isinstance(payload, dict) else []
    except Exception:
        app.logger.exception('Could not read surgical instruments catalogue')
        return
    if not products:
        return
    try:
        if not _medicine_table_has_rows():
            return
        existing_refs = {
            row[0] for row in db.session.execute(
                text("SELECT short_composition2 FROM medicine WHERE short_composition2 LIKE 'IMA-%'")
            ).fetchall()
        }
        has_fts = False
        try:
            db.session.execute(text('SELECT 1 FROM medicine_fts LIMIT 1'))
            has_fts = True
        except Exception:
            db.session.rollback()
    except Exception:
        db.session.rollback()
        return

    added = 0
    try:
        for item in products:
            name = (item.get('name') or '').strip()
            if not name:
                continue
            key = item.get('product_url') or f"{name}|{item.get('supplier','')}|{item.get('category_page','')}"
            ref = 'IMA-' + hashlib.sha1(key.encode('utf-8')).hexdigest()[:12].upper()
            if ref in existing_refs:
                continue
            existing_refs.add(ref)
            spec = (item.get('specification') or '').strip()
            category_page = (item.get('category_page') or item.get('category_name') or '').strip()
            supplier = (item.get('supplier') or '').strip() or 'Multi-brand supplier'
            city = (item.get('supplier_city') or '').strip()
            if city and city.lower() not in supplier.lower():
                manufacturer = f'{supplier} · {city}'
            else:
                manufacturer = supplier
            spec_full = spec
            if item.get('description'):
                spec_full = f"{spec_full}; {item['description']}".strip('; ')
            if not spec_full:
                spec_full = f'{category_page or "Surgical instrument"} — supplier: {supplier}'
            price = item.get('price')
            try:
                price_val = float(price) if price is not None and float(price) > 0 else None
            except (TypeError, ValueError):
                price_val = None
            price_text = str(item.get('price_text') or '')
            unit_match = _re_app.search(r'/\s*([A-Za-z][A-Za-z ]{0,20})', price_text)
            unit = unit_match.group(1).strip() if unit_match else 'Unit'
            group = _instrument_group(name, category_page, spec_full)
            med = Medicine(
                name=name[:255],
                price=price_val,
                is_discontinued=False,
                manufacturer_name=manufacturer[:255],
                medicine_type='instrument',
                pack_size_label=unit[:150],
                short_composition1=category_page[:255],
                short_composition2=ref,
                composition=((spec_full or name))[:520],
                dosage_form=group[:60],
                strength='',
                category='Surgical',
                prescription_required=False,
                specification=spec_full,
            )
            db.session.add(med)
            db.session.flush()
            if has_fts:
                db.session.execute(
                    text(
                        'INSERT INTO medicine_fts(rowid, name, composition, manufacturer_name, category) '
                        'VALUES (:rowid, :name, :composition, :manufacturer_name, :category)'
                    ),
                    {
                        'rowid': med.id,
                        'name': med.name,
                        'composition': f'{spec_full} {category_page} {group}',
                        'manufacturer_name': med.manufacturer_name,
                        'category': med.category,
                    },
                )
            added += 1
        if added:
            db.session.commit()
            _medicine_facets_cache = None
            app.logger.info('Seeded %s surgical instruments into marketplace catalogue', added)
        else:
            db.session.rollback()
    except Exception:
        db.session.rollback()
        app.logger.exception('Failed seeding surgical instruments')


with app.app_context():
    db.create_all()
    _migrate_user_columns()
    _migrate_doctor_website_columns()
    _migrate_pharmacy_columns()
    _migrate_medicine_columns()
    _seed_facility_types()
    _seed_demo_data()

# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
# READ REPLICA HELPER
# If REPLICA_DATABASE_URL is set, reporting/read-heavy queries can use a
# separate session bound to the replica engine.  Falls back to primary silently.
# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
_replica_engine = None

def _get_replica_session():
    """Return a SQLAlchemy session pointed at the read replica (or primary)."""
    global _replica_engine
    replica_url = app.config.get('REPLICA_DATABASE_URL')
    if replica_url and _replica_engine is None:
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        _replica_engine = create_engine(
            replica_url,
            pool_size=5,
            max_overflow=10,
            pool_pre_ping=True,
            pool_recycle=1800,
        )
    if _replica_engine:
        from sqlalchemy.orm import Session as _Session
        return _Session(bind=_replica_engine)
    return db.session   # fall back to primary


# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
# SEED HELPER â€” populate demo prescriptions & lab orders for guest accounts
# â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
# Canonical roles used in User.role
ROLE_PATIENT = 'Patient'
ROLE_DOCTOR = 'Doctor'
ROLE_PATHOLOGY = 'Pathology Lab'
ROLE_PHARMACY = 'Clinic / Hospital'
ROLE_ADMIN = 'Administrator'
# New Google OAuth user until they pick an account type
ROLE_PENDING = 'Pending'

# Map signup form values â†’ canonical role strings
ROLE_ALIASES = {
    'patient': ROLE_PATIENT,
    'doctor': ROLE_DOCTOR,
    'hospital': ROLE_PHARMACY,
    'clinic': ROLE_PHARMACY,
    'clinic / hospital': ROLE_PHARMACY,
    'pathology': ROLE_PATHOLOGY,
    'pathology_lab': ROLE_PATHOLOGY,
    'pathology lab': ROLE_PATHOLOGY,
    'administrator': ROLE_ADMIN,
    'admin': ROLE_ADMIN,
    'administrators': ROLE_ADMIN,
}


def normalize_role(raw):
    if not raw:
        return ROLE_PATIENT
    t = raw.strip()
    tl = t.lower()
    if tl in ('patient', 'patients'):
        return ROLE_PATIENT
    if tl in ('doctor', 'doctors'):
        return ROLE_DOCTOR
    if 'pathology' in tl:
        return ROLE_PATHOLOGY
    if tl in ('administrator', 'admin', 'administrators'):
        return ROLE_ADMIN
    if ('clinic' in tl and 'hospital' in tl) or tl in ('hospital', 'pharmacy'):
        return ROLE_PHARMACY
    key = tl.replace(' ', '_').replace('/', '_')
    while '__' in key:
        key = key.replace('__', '_')
    if key in ROLE_ALIASES:
        return ROLE_ALIASES[key]
    if t in (ROLE_PATIENT, ROLE_DOCTOR, ROLE_PATHOLOGY, ROLE_PHARMACY, ROLE_ADMIN, 'Hospital'):
        return ROLE_PHARMACY if t == 'Hospital' else t
    return t.title()


def home_url_for_user(user):
    if user.role == ROLE_PENDING:
        return url_for('oauth_choose_role')
    if user.role == ROLE_DOCTOR:
        return url_for('doctor_home')
    if user.role == ROLE_PATIENT:
        return url_for('patient_prescriptions')
    if user.role == ROLE_PATHOLOGY:
        return url_for('pathology_lab_home')
    if user.role == ROLE_ADMIN:
        return url_for('admin_home')
    if user.role in (ROLE_PHARMACY, 'Hospital'):
        return url_for('pharmacy_prescriptions')
    return url_for('landing')


def onboarding_url_for_role(role):
    if role == ROLE_PATIENT:
        return url_for('onboarding_patient')
    if role == ROLE_DOCTOR:
        return url_for('onboarding_doctor')
    if role == ROLE_PATHOLOGY:
        return url_for('onboarding_pathology')
    if role in (ROLE_PHARMACY, 'Hospital'):
        return url_for('pharmacy_prescriptions')
    if role == ROLE_ADMIN:
        return url_for('admin_home')
    if role == ROLE_PENDING:
        return url_for('oauth_choose_role')
    return url_for('landing')


# ----------------------------------------------------------------------
# SCHEMAS (Validation)
class UserRegistrationSchema(ma.Schema):
    name = fields.Str(required=True, validate=validate.Length(min=2, max=100))
    email = fields.Email(required=True)
    password = fields.Str(required=True, validate=validate.Length(min=8))
    role = fields.Str(required=True)

registration_schema = UserRegistrationSchema()


def log_action(action, details=None):
    """Utility to record administrative or security events."""
    try:
        user_id = session.get('user_id')
        log = AuditLog(
            user_id=user_id,
            action=action,
            ip_address=request.remote_addr,
            details=details
        )
        db.session.add(log)
        db.session.commit()
    except Exception as e:
        app.logger.error(f"Failed to write audit log: {str(e)}")


# ----------------------------------------------------------------------
@app.before_request
def load_user():
    """Make the logged-in user available as g.user in every request."""
    if session.get('user_id'):
        uid = session.get('user_id')
        g.user = db.session.get(User, uid) if uid else None
    else:
        g.user = None


@app.before_request
def ensure_onboarding_complete():
    """Pending Google users must pick a role; others complete role-specific onboarding."""
    if not g.user:
        return
    ep = request.endpoint
    if not ep or ep == 'static':
        return

    if g.user.role == ROLE_PENDING:
        if ep in ('oauth_choose_role', 'logout'):
            return
        return redirect(url_for('oauth_choose_role'))

    if getattr(g.user, 'onboarding_complete', True):
        return
    allowed = {'onboarding_patient', 'onboarding_doctor', 'onboarding_pathology', 'logout'}
    if ep in allowed:
        return
    return redirect(onboarding_url_for_role(g.user.role))


# ----------------------------------------------------------------------
# PUBLIC PAGES
@app.route('/')
def landing():
    return render_template('landing.html')

@app.route('/feature/<path:feature_slug>')
def feature_stub(feature_slug):
    """Dynamic stub for undeveloped modules in the mega menu."""
    title = feature_slug.replace('-', ' ').title()
    return render_template('feature_stub.html', title=title)

@app.route('/health')
def health_check():
    """Service health monitoring."""
    try:
        db.session.execute(text('SELECT 1'))
        return {
            'status': 'healthy',
            'database': 'connected',
            'timestamp': datetime.datetime.utcnow().isoformat()
        }, 200
    except Exception as e:
        app.logger.error(f"Health check failed: {str(e)}")
        return {'status': 'unhealthy', 'error': 'Database connection failed'}, 500

@app.route('/upload', methods=['POST'])
def upload():
    """Stub endpoint â€” satisfies platform health probes."""
    return {'status': 'ok'}, 200

@app.route('/getting-started')
def getting_started():
    return render_template('getting-started.html')

@app.route('/guest-login')
def guest_login():
    """One-click guest session for testing — creates/reuses a guest account."""
    role = request.args.get('role', 'patient').lower()
    role_map = {
        'patient':   ROLE_PATIENT,
        'doctor':    ROLE_DOCTOR,
        'pathology': ROLE_PATHOLOGY,
        'admin':     ROLE_ADMIN,
        'hospital':  ROLE_PHARMACY,
    }
    canonical = role_map.get(role, ROLE_PATIENT)
    guest_email = f'guest_{role}@careconnect.dev'

    user = User.query.filter_by(email=guest_email).first()
    if not user:
        user = User(
            name=f'Demo {canonical}',
            email=guest_email,
            role=canonical,
            organization='CareConnect Demo Network' if canonical != ROLE_PATIENT else None,
            onboarding_complete=True,
        )
        user.set_password('guest_demo_2026')
        db.session.add(user)
        db.session.commit()
    elif user.role != canonical or not user.onboarding_complete:
        user.role = canonical
        user.onboarding_complete = True
        db.session.commit()

    session['user_id'] = user.id
    flash(f'Logged in as Demo {canonical}.', 'info')
    return redirect(home_url_for_user(user))

@app.route('/for-patients')
def patients_info():
    return render_template('patients_info.html')

@app.route('/for-providers')
def providers_info():
    return render_template('providers_info.html')


_LEGAL_PAGES = {
    'security': {
        'title': 'Security & Encryption',
        'badge': 'Zero-Trust Infrastructure',
        'subtitle': 'AES-256 encryption at rest, TLS 1.3 in transit, and post-quantum key exchange protecting every clinical record.',
        'sections': [
            ('End-to-End Clinical Encryption', 'All patient health information, prescriptions, lab orders, and messaging payloads are encrypted at rest using AES-256 and in transit over TLS 1.3.'),
            ('Role-Based Access & Audit Trails', 'Every clinical read and write is scoped by verified role permissions and logged in an immutable audit trail for compliance review.'),
            ('Infrastructure & Availability', 'CareConnect operates on redundant cloud infrastructure with automated backups, continuous health checks, and a 99.9% uptime SLA.'),
        ],
    },
    'legal': {
        'title': 'Legal & Compliance',
        'badge': 'Regulatory Overview',
        'subtitle': 'Governance, regulatory disclosures, and clinical software standards for CareConnect Health Inc.',
        'sections': [
            ('Platform Governance', 'CareConnect Health Inc. provides clinical coordination, electronic prescribing, and practice management software to licensed healthcare organizations and patients.'),
            ('Regulatory Alignment', 'Our workflows are designed to support HIPAA, HL7 FHIR R4 interoperability, and regional pharmacy and laboratory compliance requirements.'),
            ('Compliance Inquiries', 'For legal notices, Business Associate Agreements (BAAs), or regulatory requests, reach our legal team at legal@careconnect.health.'),
        ],
    },
    'privacy': {
        'title': 'Privacy Policy',
        'badge': 'Data Stewardship',
        'subtitle': 'How CareConnect collects, protects, and limits the use of personal and clinical information.',
        'sections': [
            ('Data Minimization', 'We collect only the information required to deliver clinical care coordination, appointment scheduling, prescriptions, and account security.'),
            ('No Third-Party Data Sales', 'CareConnect never sells, rents, or monetizes patient or provider health data for advertising or third-party marketing.'),
            ('Your Rights', 'Patients and providers may request data export, correction, or account deletion at any time through our support desk.'),
        ],
    },
    'terms': {
        'title': 'Terms of Service',
        'badge': 'User Agreement',
        'subtitle': 'Terms governing access to and use of the CareConnect healthcare networking platform.',
        'sections': [
            ('Acceptable Clinical Use', 'Provider accounts are restricted to authorized clinicians, pharmacies, and laboratories using the platform for legitimate care delivery.'),
            ('Medical Disclaimer', 'CareConnect facilitates care coordination and clinical documentation; licensed healthcare professionals remain solely responsible for clinical decisions.'),
            ('Account Security', 'Users are responsible for safeguarding login credentials and reporting any suspected unauthorized access immediately.'),
        ],
    },
    'hipaa': {
        'title': 'HIPAA Notice of Privacy Practices',
        'badge': 'HIPAA Compliance',
        'subtitle': 'Standards and safeguards governing Protected Health Information (PHI) on CareConnect.',
        'sections': [
            ('Protected Health Information', 'PHI is accessed strictly for treatment, payment, and healthcare operations in accordance with federal privacy and security rules.'),
            ('Business Associate Agreements', 'CareConnect executes Business Associate Agreements (BAAs) with covered entities and partner clinics prior to handling PHI.'),
            ('Breach Notification', 'We maintain documented incident response procedures and notify affected organizations promptly in accordance with HIPAA Breach Notification Rules.'),
        ],
    },
    'accessibility': {
        'title': 'Accessibility Statement',
        'badge': 'Inclusive Care',
        'subtitle': 'Our commitment to WCAG 2.1 AA accessibility across patient and clinician workflows.',
        'sections': [
            ('Keyboard & Screen Reader Support', 'Core navigation, forms, and clinical dashboards are built with semantic HTML, ARIA landmarks, and keyboard-accessible controls.'),
            ('Visual Clarity', 'Typography, contrast ratios, and responsive layouts are tested across desktop and mobile viewports for legibility.'),
            ('Accessibility Feedback', 'If you encounter an accessibility barrier, contact accessibility@careconnect.health and our engineering team will prioritize a fix.'),
        ],
    },
}


@app.route('/about')
def about():
    """Public About Us page."""
    return render_template('about.html')


@app.route('/contact', methods=['GET', 'POST'])
def contact():
    """Public Contact Us page with contact info and inquiry submission."""
    if request.method == 'POST':
        name = (request.form.get('name') or '').strip()
        email = (request.form.get('email') or '').strip()
        organization = (request.form.get('organization') or '').strip()
        topic = (request.form.get('topic') or 'General Inquiry').strip()
        message = (request.form.get('message') or '').strip()

        if not name or not email or not message:
            flash('Please fill in your name, email address, and message.', 'danger')
            return render_template(
                'contact.html',
                form_data={
                    'name': name,
                    'email': email,
                    'organization': organization,
                    'topic': topic,
                    'message': message,
                },
            ), 400

        inquiry = ContactInquiry(
            name=name,
            email=email,
            organization=organization or None,
            topic=topic or 'General Inquiry',
            message=message,
        )
        db.session.add(inquiry)
        db.session.commit()
        flash('Thank you for reaching out! Our team has received your message and will respond within 1 business day.', 'success')
        return redirect(url_for('contact'))

    return render_template('contact.html', form_data={})


@app.route('/legal/<page>')
def legal_page(page):
    """Public legal, security, privacy, terms, HIPAA, and accessibility pages."""
    info = _LEGAL_PAGES.get(page)
    if not info:
        return redirect(url_for('about'))
    return render_template('legal.html', page_slug=page, info=info)


@app.route('/abha')
def abha_page():
    """Public ABHA Health ID & ABDM integration page."""
    return render_template('abha.html')


@app.route('/vaccination')
def vaccination():
    """Public Easy Book Vaccination page."""
    return render_template('vaccination.html')


@app.route('/api/doctors/reviews', methods=['GET'])
def api_list_doctor_reviews():
    doctor_name = (request.args.get('doctor_name') or '').strip()
    q = DoctorReview.query
    if doctor_name:
        q = q.filter(DoctorReview.doctor_name == doctor_name)
    reviews = q.order_by(DoctorReview.created_at.desc()).limit(30).all()
    return jsonify([r.to_dict() for r in reviews])


@app.route('/api/doctors/reviews', methods=['POST'])
def api_create_doctor_review():
    data = request.get_json(silent=True) or {}
    doctor_name = (data.get('doctor_name') or '').strip()
    reviewer_name = (data.get('reviewer_name') or '').strip()
    reviewer_city = (data.get('reviewer_city') or 'Pune').strip()
    comment = (data.get('comment') or '').strip()
    try:
        rating = max(1, min(5, int(data.get('rating', 5))))
    except (TypeError, ValueError):
        rating = 5

    if not doctor_name or not reviewer_name or not comment:
        return jsonify({'error': 'doctor_name, reviewer_name, and comment are required'}), 400

    rev = DoctorReview(
        doctor_name=doctor_name,
        reviewer_name=reviewer_name,
        reviewer_city=reviewer_city or 'Pune',
        rating=rating,
        comment=comment,
    )
    db.session.add(rev)
    db.session.commit()
    return jsonify(rev.to_dict()), 201

@app.route('/marketplace')
def marketplace():
    return render_template('marketplace.html')


# ─── Indian Medicine Dataset Helpers & APIs ──────────────────────────────────
_medicine_facets_cache = None


def _build_fts_query(raw_q):
    """Turn arbitrary user input into a safe SQLite FTS5 prefix query."""
    tokens = _re_app.findall(r'[A-Za-z0-9]+', raw_q or '')
    if not tokens:
        return ''
    return ' AND '.join(f'"{t}"*' for t in tokens[:8])


def _get_medicine_facets():
    """Return cached category & dosage-form counts for the Indian Medicine DB."""
    global _medicine_facets_cache
    if _medicine_facets_cache is not None:
        return _medicine_facets_cache
    try:
        total = db.session.execute(text('SELECT COUNT(*) FROM medicine')).scalar() or 0
        if total == 0:
            return {'total': 0, 'active': 0, 'discontinued': 0, 'categories': [], 'dosage_forms': [], 'manufacturers': 0}
        active = db.session.execute(text('SELECT COUNT(*) FROM medicine WHERE is_discontinued = 0')).scalar() or 0
        manufacturers = db.session.execute(
            text("SELECT COUNT(DISTINCT manufacturer_name) FROM medicine WHERE manufacturer_name != ''")
        ).scalar() or 0
        cat_rows = db.session.execute(
            text("SELECT category, COUNT(*) AS cnt FROM medicine WHERE category IS NOT NULL AND category != '' "
                 "GROUP BY category ORDER BY cnt DESC")
        ).fetchall()
        form_rows = db.session.execute(
            text("SELECT dosage_form, COUNT(*) AS cnt FROM medicine WHERE dosage_form IS NOT NULL AND dosage_form != '' "
                 "GROUP BY dosage_form ORDER BY cnt DESC")
        ).fetchall()
        _medicine_facets_cache = {
            'total': total,
            'active': active,
            'discontinued': total - active,
            'manufacturers': manufacturers,
            'categories': [{'name': r[0], 'count': r[1]} for r in cat_rows],
            'dosage_forms': [{'name': r[0], 'count': r[1]} for r in form_rows],
        }
        return _medicine_facets_cache
    except Exception:
        return {'total': 0, 'active': 0, 'discontinued': 0, 'categories': [], 'dosage_forms': [], 'manufacturers': 0}


def _medicine_table_has_rows():
    try:
        return bool(db.session.execute(text('SELECT 1 FROM medicine LIMIT 1')).first())
    except Exception:
        return False


def _query_medicines(q='', category='', dosage_form='', rx_only=None,
                     include_discontinued=False, sort='relevance', page=1, per_page=24):
    """Fast FTS5-backed search/filter/paginate over the `medicine` table."""
    q = (q or '').strip()
    page = max(1, int(page or 1))
    per_page = max(1, min(int(per_page or 24), 100))
    offset = (page - 1) * per_page

    where = []
    params = {}

    if not include_discontinued:
        where.append('m.is_discontinued = 0')
    if category and category.lower() != 'all':
        where.append('LOWER(m.category) = :category')
        params['category'] = category.lower()
    if dosage_form and dosage_form.lower() != 'all':
        where.append('LOWER(m.dosage_form) = :dosage_form')
        params['dosage_form'] = dosage_form.lower()
    if rx_only is not None:
        where.append('m.prescription_required = :rx')
        params['rx'] = 1 if rx_only else 0

    use_fts = False
    fts_expr = _build_fts_query(q)
    if q and fts_expr:
        try:
            db.session.execute(text('SELECT 1 FROM medicine_fts LIMIT 1'))
            use_fts = True
        except Exception:
            use_fts = False

    if use_fts:
        params['fts'] = fts_expr
        join_sql = 'FROM medicine_fts JOIN medicine m ON m.id = medicine_fts.rowid'
        where.append('medicine_fts MATCH :fts')
        if sort == 'price_asc':
            order_sql = 'ORDER BY CASE WHEN m.price IS NULL THEN 1 ELSE 0 END, m.price ASC, m.name ASC'
        elif sort == 'price_desc':
            order_sql = 'ORDER BY CASE WHEN m.price IS NULL THEN 1 ELSE 0 END, m.price DESC, m.name ASC'
        elif sort == 'name_asc':
            order_sql = 'ORDER BY m.name ASC'
        else:
            order_sql = 'ORDER BY bm25(medicine_fts, 10.0, 6.0, 2.0, 1.0), m.name ASC'
    else:
        join_sql = 'FROM medicine m'
        if q:
            where.append('(LOWER(m.name) LIKE :like_q OR LOWER(m.composition) LIKE :like_q OR LOWER(m.manufacturer_name) LIKE :like_q)')
            params['like_q'] = f'%{q.lower()}%'
        if sort == 'price_asc':
            order_sql = 'ORDER BY CASE WHEN m.price IS NULL THEN 1 ELSE 0 END, m.price ASC, m.name ASC'
        elif sort == 'price_desc':
            order_sql = 'ORDER BY CASE WHEN m.price IS NULL THEN 1 ELSE 0 END, m.price DESC, m.name ASC'
        else:
            order_sql = 'ORDER BY m.name ASC'

    where_sql = ('WHERE ' + ' AND '.join(where)) if where else ''

    count_sql = f'SELECT COUNT(*) {join_sql} {where_sql}'
    total = db.session.execute(text(count_sql), params).scalar() or 0

    data_sql = (
        f'SELECT m.id, m.name, m.price, m.is_discontinued, m.manufacturer_name, '
        f'm.medicine_type, m.pack_size_label, m.short_composition1, m.short_composition2, '
        f'm.composition, m.dosage_form, m.strength, m.category, m.prescription_required, '
        f'm.specification '
        f'{join_sql} {where_sql} {order_sql} LIMIT :limit OFFSET :offset'
    )
    rows = db.session.execute(text(data_sql), {**params, 'limit': per_page, 'offset': offset}).mappings().all()

    meds = [
        Medicine(
            id=r['id'],
            name=r['name'],
            price=r['price'],
            is_discontinued=bool(r['is_discontinued']),
            manufacturer_name=r['manufacturer_name'],
            medicine_type=r['medicine_type'],
            pack_size_label=r['pack_size_label'],
            short_composition1=r['short_composition1'],
            short_composition2=r['short_composition2'],
            composition=r['composition'],
            dosage_form=r['dosage_form'],
            strength=r['strength'],
            category=r['category'],
            prescription_required=bool(r['prescription_required']),
            specification=r['specification'],
        )
        for r in rows
    ]
    total_pages = max(1, (total + per_page - 1) // per_page)
    return meds, total, page, total_pages


@app.route('/api/medicines/stats')
def api_medicines_stats():
    """Aggregate statistics for the imported Indian Medicine Dataset."""
    return jsonify(_get_medicine_facets())


@app.route('/api/medicines/search')
def api_medicines_search():
    """Fast FTS5 search/autocomplete over the Indian Medicine Dataset."""
    q = (request.args.get('q') or '').strip()
    category = (request.args.get('category') or '').strip()
    dosage_form = (request.args.get('dosage_form') or '').strip()
    sort = (request.args.get('sort') or 'relevance').strip()
    include_disc = (request.args.get('include_discontinued') or '').lower() in ('true', '1')
    rx_param = request.args.get('prescription_required')
    rx_only = (rx_param.lower() in ('true', '1')) if rx_param is not None and rx_param != '' else None
    include_facets = (request.args.get('include_facets') or '').lower() in ('true', '1')

    try:
        page = int(request.args.get('page', 1))
    except (TypeError, ValueError):
        page = 1
    try:
        limit = int(request.args.get('limit', 20))
    except (TypeError, ValueError):
        limit = 20

    meds, total, page, total_pages = _query_medicines(
        q=q,
        category=category,
        dosage_form=dosage_form,
        rx_only=rx_only,
        include_discontinued=include_disc,
        sort=sort,
        page=page,
        per_page=limit,
    )

    payload = {
        'query': q,
        'total': total,
        'page': page,
        'per_page': min(max(limit, 1), 100),
        'total_pages': total_pages,
        'results': [m.to_pharma_dict() for m in meds],
    }
    if include_facets:
        payload['facets'] = _get_medicine_facets()
    return jsonify(payload)


@app.route('/api/medicines/<int:med_id>')
def api_medicine_detail(med_id):
    """Full medicine record plus cheaper/same-composition generic alternatives."""
    med = db.session.get(Medicine, med_id)
    if not med:
        return jsonify({'error': 'Medicine not found', 'id': med_id}), 404

    alternatives = []
    if med.composition:
        alt_rows = (
            Medicine.query
            .filter(
                Medicine.composition == med.composition,
                Medicine.id != med.id,
                Medicine.is_discontinued == False,
            )
            .order_by(
                text('CASE WHEN price IS NULL THEN 1 ELSE 0 END'),
                Medicine.price.asc(),
                Medicine.name.asc(),
            )
            .limit(12)
            .all()
        )
        base_price = float(med.price) if med.price is not None else None
        for alt in alt_rows:
            d = alt.to_pharma_dict()
            if base_price is not None and alt.price is not None:
                diff = round(base_price - float(alt.price), 2)
                d['savings'] = diff if diff > 0 else 0.0
                d['savings_pct'] = round((diff / base_price) * 100, 1) if (diff > 0 and base_price > 0) else 0.0
            else:
                d['savings'] = 0.0
                d['savings_pct'] = 0.0
            alternatives.append(d)

    return jsonify({
        'medicine': med.to_pharma_dict(),
        'marketplace': med.to_marketplace_dict(),
        'alternatives': alternatives,
    })


@app.route('/api/marketplace/products')
def api_marketplace_products():
    """Serve marketplace catalogue from the Indian Medicine DB (with pagination),
    falling back to static products.json if the DB table is empty."""
    q           = (request.args.get('q') or '').strip()
    category    = (request.args.get('category') or '').strip()
    dosage_form = (request.args.get('dosage_form') or '').strip()
    sort        = (request.args.get('sort') or 'relevance').strip()
    rx_only_raw = request.args.get('prescription_required')
    rx_only     = (rx_only_raw.lower() in ('true', '1')) if rx_only_raw not in (None, '', 'all') else None
    include_disc = (request.args.get('include_discontinued') or '').lower() in ('true', '1')

    try:
        page = max(1, int(request.args.get('page', 1)))
    except (TypeError, ValueError):
        page = 1
    try:
        per_page = max(1, min(int(request.args.get('per_page', 24)), 100))
    except (TypeError, ValueError):
        per_page = 24

    if _medicine_table_has_rows():
        meds, total, page, total_pages = _query_medicines(
            q=q,
            category=category,
            dosage_form=dosage_form,
            rx_only=rx_only,
            include_discontinued=include_disc,
            sort=sort,
            page=page,
            per_page=per_page,
        )
        facets = _get_medicine_facets()
        return jsonify({
            'products': [m.to_marketplace_dict() for m in meds],
            'categories': [c['name'] for c in facets['categories']],
            'dosage_forms': [f['name'] for f in facets['dosage_forms']],
            'total': total,
            'dataset_total': facets['active'],
            'manufacturers_count': facets['manufacturers'],
            'page': page,
            'per_page': per_page,
            'total_pages': total_pages,
            'source': 'indian_medicine_dataset',
        })

    # Fallback: legacy JSON catalogue
    products_path = os.path.join(app.static_folder, 'data', 'marketplace', 'products.json')
    if not os.path.exists(products_path):
        products_path = os.path.join(app.static_folder, 'data', 'products.json')

    if not os.path.exists(products_path):
        return jsonify({'products': [], 'categories': [], 'total': 0, 'page': 1, 'total_pages': 1})

    with open(products_path, 'r', encoding='utf-8') as f:
        data = json.load(f)

    all_products = data.get('products', data) if isinstance(data, dict) else data
    products = list(all_products)

    if q:
        ql = q.lower()
        products = [p for p in products if
                    ql in p.get('name', '').lower() or
                    ql in p.get('generic_name', '').lower() or
                    ql in p.get('manufacturer', '').lower()]
    if category and category.lower() != 'all':
        cl = category.lower()
        products = [p for p in products if p.get('category', '').lower() == cl]
    if rx_only is not None:
        products = [p for p in products if p.get('prescription_required') == rx_only]

    categories = sorted({p.get('category', '') for p in all_products if p.get('category')})
    return jsonify({
        'products': products,
        'categories': categories,
        'dosage_forms': [],
        'total': len(products),
        'dataset_total': len(all_products),
        'page': 1,
        'per_page': len(products) or per_page,
        'total_pages': 1,
        'source': 'products_json_fallback',
    })


@app.route('/api/marketplace/checkout', methods=['POST'])
def api_marketplace_checkout():
    """Simple order stub — logs the order and returns a reference ID."""
    data  = request.get_json(silent=True) or {}
    items = data.get('items', [])
    total = data.get('total', 0)

    if not items:
        return jsonify({'success': False, 'error': 'Cart is empty'}), 400

    order_id = f'ORD-{uuid.uuid4().hex[:8].upper()}'
    log_action('Marketplace.checkout',
               f'Order {order_id} — {len(items)} items — ₹{total:.2f}')

    return jsonify({'success': True, 'order_id': order_id,
                    'message': f'Order {order_id} placed successfully'})

# â”€â”€â”€ OpenFDA Pharma Intelligence API â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
from flask import jsonify

_openfda_cache = None          # in-memory cache so JSON is only read once

def _load_openfda():
    """Load openfda_drugs.json once, preferring MongoDB if available."""
    global _openfda_cache
    if _openfda_cache is not None:
        return _openfda_cache

    # 1ï¸âƒ£  Try MongoDB
    try:
        from pymongo import MongoClient
        client = MongoClient("mongodb://localhost:27017", serverSelectionTimeoutMS=1500)
        client.server_info()
        coll = client["pharma_db"]["drugs"]
        _openfda_cache = list(coll.find({}, {"_id": 0}))
        app.logger.info("OpenFDA: loaded %d docs from MongoDB", len(_openfda_cache))
        return _openfda_cache
    except Exception:
        pass

    # 2ï¸âƒ£  Fall back to JSON file
    fda_path = os.path.join(app.static_folder, "data", "openfda_drugs.json")
    if os.path.exists(fda_path):
        with open(fda_path, "r", encoding="utf-8") as f:
            _openfda_cache = json.load(f)
        app.logger.info("OpenFDA: loaded %d docs from JSON fallback", len(_openfda_cache))
        return _openfda_cache

    _openfda_cache = []
    return _openfda_cache


@app.route("/api/pharma/search")
def pharma_search():
    """Search drug profiles (OpenFDA, falling back to Indian Medicine Dataset)."""
    q      = (request.args.get("q", "") or "").strip()
    source = (request.args.get("source", "auto") or "auto").lower()
    try:
        limit = min(max(int(request.args.get("limit", 20)), 1), 100)
    except (TypeError, ValueError):
        limit = 20

    docs = [] if source == "indian" else _load_openfda()
    if docs and source != "indian":
        ql = q.lower()
        if not ql:
            results = docs[:limit]
        else:
            results = [
                d for d in docs
                if ql in d.get("drug_name", "")
                or any(ql in b.lower() for b in d.get("brand_names", []))
                or any(ql in s.lower() for s in d.get("side_effects", []))
            ][:limit]
        if results or source == "openfda":
            return jsonify({"query": q, "total": len(results), "source": "openfda", "results": results})

    # Fallback / Indian Medicine Dataset
    if _medicine_table_has_rows():
        meds, total, _, _ = _query_medicines(q=q, page=1, per_page=limit)
        return jsonify({
            "query":   q,
            "total":   total,
            "source":  "indian_medicine_dataset",
            "results": [m.to_pharma_dict() for m in meds],
        })

    return jsonify({"query": q, "total": 0, "source": "none", "results": []})


@app.route("/api/pharma/drug/<name>")
def pharma_drug(name):
    """Full profile for one drug by canonical name (OpenFDA or Indian Medicine Dataset)."""
    docs = _load_openfda()
    name_lower = name.lower()
    match = next(
        (d for d in docs if d.get("drug_name", "") == name_lower),
        None
    )
    if match:
        return jsonify(match)

    if _medicine_table_has_rows():
        med = Medicine.query.filter(db.func.lower(Medicine.name) == name_lower).first()
        if med:
            return jsonify(med.to_pharma_dict())

    return jsonify({"error": "Drug not found", "name": name}), 404


@app.route('/doctors')
def doctors():
    return render_template('doctors.html')

@app.route('/insurance')
def insurance():
    return render_template('insurance.html')


@app.route('/onboarding')
def onboarding_hub():
    """Choose how you will use CareConnect before sign-up."""
    return render_template('onboarding_hub.html')

# ----------------------------------------------------------------------
# PROFILE CREATION
@app.route('/create-profile', methods=['GET', 'POST'])
@limiter.limit("10 per hour")
def create_profile():
    if request.method == 'POST':
        # Validate Input (only the registration fields — the form also carries
        # a CSRF token, which is not part of the schema).
        form_data = {
            'name': (request.form.get('name') or '').strip(),
            'email': (request.form.get('email') or '').strip().lower(),
            'password': request.form.get('password') or '',
            'role': (request.form.get('role') or 'patient').strip(),
        }
        errors = registration_schema.validate(form_data)
        if errors:
            for field, msgs in errors.items():
                flash(f"{field.capitalize()}: {', '.join(msgs)}", 'danger')
            return redirect(url_for('getting_started'))

        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password')
        role = normalize_role(request.form.get('role'))

        existing_user = User.query.filter_by(email=email).first()
        if existing_user:
            # A doctor may have pre-added this patient to their clinic roster.
            # Let the patient claim that record on first sign-up instead of
            # blocking them with "Email already registered".
            if (existing_user.role == ROLE_PATIENT and role == ROLE_PATIENT
                    and not existing_user.password_hash):
                existing_user.name = name
                existing_user.set_password(password)
                existing_user.onboarding_complete = False
                db.session.commit()
                session['user_id'] = existing_user.id
                log_action('Register', f'Patient {email} claimed clinic record')
                flash('Your clinic record has been linked to this account.', 'success')
                flash('Complete the short onboarding for your account type.', 'info')
                return redirect(onboarding_url_for_role(role))
            flash('Email already registered', 'danger')
            return redirect(url_for('getting_started'))

        needs_onboarding = role in (ROLE_PATIENT, ROLE_DOCTOR, ROLE_PATHOLOGY)
        new_user = User(
            name=name,
            email=email,
            role=role,
            onboarding_complete=not needs_onboarding,
        )
        new_user.set_password(password)
        db.session.add(new_user)
        db.session.commit()

        session['user_id'] = new_user.id
        log_action("Register", f"New account created for {email} as {role}")
        flash('Account created.', 'success')
        if needs_onboarding:
            flash('Complete the short onboarding for your account type.', 'info')
            return redirect(onboarding_url_for_role(role))
        return redirect(home_url_for_user(new_user))

    return render_template('create-profile.html')

# ----------------------------------------------------------------------
# AUTHENTICATION
@app.route('/login', methods=['GET', 'POST'])
@limiter.limit("10 per minute", exempt_when=lambda: request.method == 'GET')
def login():
    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password')

        user = User.query.filter_by(email=email).first()
        if user and user.check_password(password):
            session['user_id'] = user.id
            log_action("Login", "Standard credentials login")
            if user.role == ROLE_PENDING:
                flash('Choose how you will use CareConnect to continue.', 'info')
                return redirect(url_for('oauth_choose_role'))
            if not getattr(user, 'onboarding_complete', True):
                return redirect(onboarding_url_for_role(user.role))
            return redirect(home_url_for_user(user))

        flash('Invalid credentials.', 'danger')
        return redirect(url_for('login'))

    return render_template('login.html')

@app.route('/google-login')
def google_login():
    if not app.config.get('GOOGLE_CLIENT_ID') or not app.config.get('GOOGLE_CLIENT_SECRET'):
        flash('Google Sign-In is not configured on this server. Please log in with your email and password.', 'warning')
        return redirect(url_for('login'))

    host = (request.host or '').split(':')[0].lower()
    if host not in ('localhost', '127.0.0.1') and request.scheme != 'https' and all(c.isdigit() or c == '.' for c in host):
        flash('Google Sign-In requires localhost or an HTTPS domain (private IP addresses are blocked by Google OAuth). Please use email and password login.', 'warning')
        return redirect(url_for('login'))

    redirect_uri = url_for('google_auth', _external=True)
    return google.authorize_redirect(redirect_uri)

@app.route('/google/auth')
def google_auth():
    try:
        token = google.authorize_access_token()
    except Exception as e:
        flash('Authentication session expired or failed. Please try again.', 'danger')
        return redirect(url_for('login'))
        
    user_info = token.get('userinfo')
    
    if user_info:
        user = User.query.filter_by(email=user_info['email']).first()
        if not user:
            user = User(
                email=user_info['email'],
                name=user_info.get('name', user_info['email']),
                google_id=user_info['sub'],
                role=ROLE_PENDING,
                onboarding_complete=False,
            )
            db.session.add(user)
            db.session.commit()

        session['user_id'] = user.id

        if user.role == ROLE_PENDING:
            flash('Please choose how you will use CareConnect.', 'info')
            return redirect(url_for('oauth_choose_role'))
        if not getattr(user, 'onboarding_complete', True):
            return redirect(onboarding_url_for_role(user.role))
        return redirect(home_url_for_user(user))

    return redirect(url_for('login'))

@app.route('/logout')
def logout():
    session.pop('user_id', None)
    flash('You have been logged out.', 'info')
    return redirect(url_for('landing'))

# ----------------------------------------------------------------------
def roles_required(*allowed_roles):
    """Require login and one of the given roles.

    Role aliases such as Pharmacy / Hospital / Clinic are normalized so legacy
    or alternate role spellings are not locked out of the Pharmacy ERP.
    """
    allowed = {normalize_role(r) for r in allowed_roles}

    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            if not g.user:
                flash('You need to log in to continue.', 'warning')
                return redirect(url_for('login'))
            r = normalize_role(g.user.role)
            if r not in allowed:
                flash('You do not have access to this page.', 'warning')
                return redirect(url_for('login'))
            return f(*args, **kwargs)
        return wrapper
    return decorator


def role_required(required_role):
    return roles_required(required_role)


# ----------------------------------------------------------------------
# GOOGLE OAUTH â€” account type (new users start as Pending until they choose)
@app.route('/oauth/choose-role', methods=['GET', 'POST'])
@roles_required(ROLE_PENDING)
def oauth_choose_role():
    if request.method == 'POST':
        raw = request.form.get('role', '').strip()
        if not raw:
            flash('Select whether you are a patient, doctor, pathology lab, hospital, or administrator.', 'warning')
            return redirect(url_for('oauth_choose_role'))
        chosen = normalize_role(raw)
        if chosen == ROLE_PENDING:
            flash('Invalid account type.', 'danger')
            return redirect(url_for('oauth_choose_role'))
        g.user.role = chosen
        if chosen in (ROLE_ADMIN, ROLE_PHARMACY):
            g.user.onboarding_complete = True
        else:
            g.user.onboarding_complete = False
        db.session.commit()
        flash('Account type saved.', 'success')
        if g.user.onboarding_complete:
            return redirect(home_url_for_user(g.user))
        return redirect(onboarding_url_for_role(chosen))

    return render_template('oauth_choose_role.html', user=g.user)


# ----------------------------------------------------------------------
# ADMINISTRATOR
@app.route('/admin')
@roles_required(ROLE_ADMIN)
def admin_home():
    users = User.query.order_by(User.id.desc()).all()
    role_counts = {}
    for u in users:
        role_counts[u.role] = role_counts.get(u.role, 0) + 1
    inquiries = ContactInquiry.query.order_by(ContactInquiry.created_at.desc()).limit(10).all()
    audit_logs = AuditLog.query.order_by(AuditLog.timestamp.desc()).limit(15).all()
    stats = {
        'total_users': len(users),
        'role_counts': role_counts,
        'prescriptions': Prescription.query.count(),
        'lab_orders': LabOrder.query.count(),
        'appointments': Appointment.query.count(),
        'inquiries': ContactInquiry.query.count(),
    }
    return render_template(
        'admin_home.html',
        user=g.user,
        users=users,
        stats=stats,
        inquiries=inquiries,
        audit_logs=audit_logs,
        valid_roles=[ROLE_PATIENT, ROLE_DOCTOR, ROLE_PATHOLOGY, ROLE_PHARMACY, ROLE_ADMIN],
    )


@app.route('/api/admin/users/<int:target_id>/role', methods=['PATCH'])
@roles_required(ROLE_ADMIN)
def api_admin_update_user_role(target_id):
    target = db.session.get(User, target_id)
    if not target:
        return jsonify({'error': 'User not found'}), 404
    data = request.get_json(silent=True) or {}
    if 'role' in data:
        new_role = normalize_role(data['role'])
        if new_role not in (ROLE_PATIENT, ROLE_DOCTOR, ROLE_PATHOLOGY, ROLE_PHARMACY, ROLE_ADMIN):
            return jsonify({'error': 'Invalid role'}), 400
        target.role = new_role
    if 'onboarding_complete' in data:
        target.onboarding_complete = bool(data['onboarding_complete'])
    db.session.commit()
    log_action('Admin.user_update', f'Updated user #{target.id} -> role={target.role}')
    return jsonify({
        'id': target.id,
        'role': target.role,
        'onboarding_complete': target.onboarding_complete,
    })


# ----------------------------------------------------------------------
# ONBOARDING (role-specific first-time setup)
@app.route('/onboarding/patient', methods=['GET', 'POST'])
@roles_required(ROLE_PATIENT)
def onboarding_patient():
    if request.method == 'POST':
        raw_phone = (request.form.get('phone') or '').strip()
        phone, err = _clean_phone(raw_phone)
        if err:
            flash(err, 'warning')
            return redirect(url_for('onboarding_patient'))
        g.user.phone = phone
        g.user.onboarding_complete = True
        db.session.commit()
        flash('Welcome â€” your patient hub is ready.', 'success')
        return redirect(url_for('patient_prescriptions'))
    return render_template('onboarding_patient.html', user=g.user)


@app.route('/onboarding/doctor', methods=['GET', 'POST'])
@roles_required(ROLE_DOCTOR)
def onboarding_doctor():
    if request.method == 'POST':
        license_id = request.form.get('medical_license', '').strip()
        specialty = request.form.get('specialty', '').strip()
        facility_type_id = request.form.get('facility_type_id')
        if not license_id or not specialty:
            flash('Please enter your license number and specialty.', 'warning')
            return redirect(url_for('onboarding_doctor'))
        council = request.form.get('council', '').strip() or None
        ft = None
        if facility_type_id:
            try:
                ft = db.session.get(FacilityType, int(facility_type_id))
            except Exception:
                ft = None
        profile = DoctorProfile.query.filter_by(user_id=g.user.id).first()
        if not profile:
            profile = DoctorProfile(user_id=g.user.id, medical_license=license_id, specialty=specialty)
            db.session.add(profile)
        profile.medical_license = license_id
        profile.specialty = specialty
        profile.council = council
        profile.facility_type_id = ft.id if ft else None
        g.user.onboarding_complete = True
        db.session.commit()
        flash('Provider profile saved. Credential verification can be added in production.', 'success')
        return redirect(url_for('doctor_home'))
    facility_types = FacilityType.query.order_by(FacilityType.name.asc()).all()
    return render_template('onboarding_doctor.html', user=g.user, facility_types=facility_types)


# ----------------------------------------------------------------------
# PATIENT DIRECTORY: browse doctors + facility types
@app.route('/find-care')
@roles_required(ROLE_PATIENT)
def find_care():
    q = (request.args.get('q') or '').strip().lower()
    facility_type_id = request.args.get('facility_type_id')

    query = DoctorProfile.query.join(User, DoctorProfile.user_id == User.id)
    if facility_type_id:
        try:
            ftid = int(facility_type_id)
            query = query.filter(DoctorProfile.facility_type_id == ftid)
        except Exception:
            pass
    if q:
        like = f"%{q}%"
        query = query.filter(
            (User.name.ilike(like)) |
            (DoctorProfile.specialty.ilike(like))
        )

    doctors = query.order_by(User.name.asc()).all()
    facility_types = FacilityType.query.order_by(FacilityType.name.asc()).all()
    return render_template(
        'find_care.html',
        doctors=doctors,
        facility_types=facility_types,
        q=request.args.get('q', ''),
        facility_type_id=str(facility_type_id or ''),
    )


@app.route('/onboarding/pathology', methods=['GET', 'POST'])
@roles_required(ROLE_PATHOLOGY)
def onboarding_pathology():
    if request.method == 'POST':
        lab_name = request.form.get('lab_name', '').strip()
        city = request.form.get('city', '').strip()
        if not lab_name or not city:
            flash('Please enter your lab name and city.', 'warning')
            return redirect(url_for('onboarding_pathology'))
        g.user.organization = lab_name
        g.user.onboarding_complete = True
        db.session.commit()
        flash('Lab profile saved â€” welcome to the network.', 'success')
        return redirect(url_for('pathology_lab_home'))
    return render_template('onboarding_pathology.html', user=g.user)


# ----------------------------------------------------------------------
# PATHOLOGY LAB
@app.route('/pathology-lab')
@roles_required(ROLE_PATHOLOGY)
def pathology_lab_home():
    lab_orders = LabOrder.query.order_by(LabOrder.ordered_at.desc()).all()
    return render_template(
        'pathology_lab_home.html',
        user=g.user,
        lab_orders=[o.to_dict() for o in lab_orders],
    )


# ----------------------------------------------------------------------
# DOCTOR PAGES
@app.route('/doctor-home')
@roles_required(ROLE_DOCTOR)
def doctor_home():
    # Appointments today
    today = datetime.datetime.now().date()
    today_start = datetime.datetime.combine(today, datetime.time.min)
    today_end = datetime.datetime.combine(today, datetime.time.max)
    
    appointments_today = Appointment.query.filter(
        Appointment.provider_id == g.user.id,
        Appointment.appointment_date >= today_start,
        Appointment.appointment_date <= today_end
    ).order_by(Appointment.appointment_date.asc()).all()

    # Pending lab orders
    pending_labs = LabOrder.query.filter(
        LabOrder.doctor_id == g.user.id,
        LabOrder.status.notin_(['Completed', 'Cancelled'])
    ).all()
    
    # Active prescriptions/patients
    active_prescriptions = Prescription.query.filter(
        Prescription.doctor_id == g.user.id,
        Prescription.status.in_(['Pending', 'Active'])
    ).all()
    
    unique_patients = set(rx.patient_name for rx in active_prescriptions if rx.patient_name)
    
    context = {
        'user': g.user,
        'appointments_count': len(appointments_today),
        'appointments': appointments_today,
        'pending_labs_count': len(pending_labs),
        'active_patients_count': len(unique_patients)
    }
    
    return render_template('doctor_home.html', **context)


@app.route('/doctor-prescriptions')
@roles_required(ROLE_DOCTOR)
def doctor_prescriptions():
    my_rx = (Prescription.query
             .filter_by(doctor_id=g.user.id)
             .order_by(Prescription.created_at.desc())
             .all())
             
    # Fetch all registered patients to populate the roster
    patients = User.query.filter_by(role=ROLE_PATIENT).order_by(User.name.asc()).all()
    
    return render_template('doctor_prescriptions.html',
                           prescriptions=[p.to_dict() for p in my_rx],
                           patients=[_serialize_patient(p) for p in patients],
                           selected_patient_id=request.args.get('patient_id', ''),
                           selected_patient_name=request.args.get('patient_name', ''),
                           selected_patient_email=request.args.get('patient_email', ''),
                           open_add_patient=request.args.get('add_patient') == '1')


def _serialize_patient(user):
    return {
        'id': user.id,
        'name': user.name,
        'email': user.email,
        'phone': user.phone or '',
    }


def _clean_phone(raw):
    """Validate and normalize a patient phone number.

    Returns (cleaned_value, error_message). Accepts common formatting
    (spaces, dashes, parentheses, leading +) and enforces 7–15 digits.
    """
    value = (raw or '').strip()
    if not value:
        return '', 'Please enter the patient\'s phone number.'
    if not _re_app.match(r'^[+()\-.\s\d]+$', value):
        return '', 'Please enter a valid phone number (digits, spaces, +, -, parentheses only).'
    digits = _re_app.sub(r'\D', '', value)
    if len(digits) < 7 or len(digits) > 15:
        return '', 'Please enter a valid phone number (7–15 digits).'
    return value[:30], None


@app.route('/api/clinic/patients', methods=['GET', 'POST'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN)
def api_clinic_patients():
    """List or quickly add a patient to the clinic roster.

    Patients created here can claim their record by signing up with the same
    email address (no password is set until then).
    """
    if request.method == 'GET':
        q = (request.args.get('q') or '').strip()
        query = User.query.filter_by(role=ROLE_PATIENT)
        if q:
            like = f'%{q}%'
            query = query.filter(
                (User.name.ilike(like)) |
                (User.email.ilike(like)) |
                (User.phone.ilike(like))
            )
        patients = query.order_by(User.name.asc()).all()
        return jsonify({'patients': [_serialize_patient(p) for p in patients]})

    data = request.get_json(silent=True) or request.form
    name = str(data.get('name') or '').strip()
    email = str(data.get('email') or '').strip().lower()
    phone, phone_err = _clean_phone(str(data.get('phone') or ''))

    if len(name) < 2:
        return jsonify({'error': 'Please enter the patient\'s full name.'}), 400
    if not email or not _re_app.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', email):
        return jsonify({'error': 'Please enter a valid patient email address.'}), 400
    if phone_err:
        return jsonify({'error': phone_err}), 400

    existing = User.query.filter_by(email=email).first()
    if existing:
        if existing.role == ROLE_PATIENT:
            if not existing.phone:
                existing.phone = phone
                db.session.commit()
            return jsonify({
                'patient': _serialize_patient(existing),
                'existing': True,
                'message': f'{existing.name} is already in the patient roster.',
            }), 200
        return jsonify({
            'error': f'That email belongs to a {existing.role} account. Use a different email for the patient.'
        }), 409

    patient = User(
        name=name[:100],
        email=email[:120],
        phone=phone,
        role=ROLE_PATIENT,
        onboarding_complete=False,
    )
    db.session.add(patient)
    db.session.commit()
    log_action('Patient.create', f'Added patient {patient.email} to clinic roster')
    return jsonify({
        'patient': _serialize_patient(patient),
        'existing': False,
        'message': f'{patient.name} added to the patient roster.',
    }), 201


# â”€â”€ Prescription CRUD API â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@app.route('/api/prescriptions', methods=['GET'])
@roles_required(ROLE_DOCTOR)
def api_list_prescriptions():
    """GET /api/prescriptions  â€” doctor's own prescriptions (JSON)."""
    status = request.args.get('status')
    q      = request.args.get('q', '').strip().lower()
    query  = Prescription.query.filter_by(doctor_id=g.user.id)
    if status:
        query = query.filter_by(status=status)
    if q:
        query = query.filter(
            Prescription.patient_name.ilike(f'%{q}%') |
            Prescription.medication.ilike(f'%{q}%')
        )
    rxs = query.order_by(Prescription.created_at.desc()).all()
    return jsonify([p.to_dict() for p in rxs])


@app.route('/api/prescriptions', methods=['POST'])
@roles_required(ROLE_DOCTOR)
def api_create_prescription():
    """POST /api/prescriptions — issue one or multiple prescriptions."""
    data = request.get_json(silent=True) or request.form
    patient_name = (data.get('patient_name') or '').strip()
    patient_email = (data.get('patient_email') or '').strip() or None
    symptoms = (data.get('symptoms') or '').strip()
    diagnosis = (data.get('diagnosis') or '').strip()
    plain_text_rx = (data.get('plain_text_rx') or '').strip()

    clinical_prefix_parts = []
    if symptoms:
        clinical_prefix_parts.append(f'Symptoms: {symptoms}')
    if diagnosis:
        clinical_prefix_parts.append(f'Diagnosis: {diagnosis}')
    clinical_prefix = ' | '.join(clinical_prefix_parts)

    meds_list = data.get('medications') if isinstance(data, dict) else None
    if isinstance(meds_list, list) and meds_list:
        if not patient_name:
            return jsonify({'error': 'patient_name is required'}), 400
        created = []
        for item in meds_list[:20]:
            if not isinstance(item, dict):
                continue
            med_name = (item.get('medication') or '').strip()
            if not med_name:
                continue
            item_notes = (item.get('notes') or '').strip()
            combined_notes = ' — '.join(p for p in (clinical_prefix, item_notes) if p) or plain_text_rx or None
            rx = Prescription(
                doctor_id=g.user.id,
                patient_name=patient_name,
                patient_email=patient_email,
                medication=med_name[:255],
                dosage=(item.get('dosage') or '').strip() or None,
                duration=(item.get('duration') or '').strip() or None,
                notes=combined_notes,
                status='Pending',
            )
            db.session.add(rx)
            db.session.flush()
            created.append(rx)

        if not created:
            return jsonify({'error': 'At least one valid medication is required'}), 400
        db.session.commit()
        log_action('Prescription.batch_create', f'{len(created)} Rx for {patient_name}')
        return jsonify({
            'created_count': len(created),
            'prescriptions': [r.to_dict() for r in created],
        }), 201

    medication = (data.get('medication') or '').strip()
    if not patient_name or not medication:
        return jsonify({'error': 'patient_name and medication are required'}), 400

    item_notes = (data.get('notes') or '').strip()
    combined_notes = ' — '.join(p for p in (clinical_prefix, item_notes) if p) or plain_text_rx or None
    rx = Prescription(
        doctor_id=g.user.id,
        patient_name=patient_name,
        patient_email=patient_email,
        medication=medication,
        dosage=(data.get('dosage') or '').strip() or None,
        duration=(data.get('duration') or '').strip() or None,
        notes=combined_notes,
        status='Pending',
    )
    db.session.add(rx)
    db.session.commit()
    log_action('Prescription.create', f'Rx #{rx.id} for {patient_name}')
    return jsonify(rx.to_dict()), 201


_AI_CLINICAL_PROTOCOLS = [
    {
        'keywords': ('fever', 'viral', 'pyrexia', 'body ache', 'chills'),
        'diagnosis': 'Acute Viral Pyrexia',
        'meds': [
            ('Paracetamol 650', '1-0-1 (SOS if fever > 100°F)', '5 days', 'After food'),
            ('Pantoprazole 40', '1-0-0', '5 days', 'Before breakfast'),
        ],
        'advice': 'Adequate oral hydration, tepid sponging if fever > 102°F, review if fever persists > 3 days.',
    },
    {
        'keywords': ('cough', 'sore throat', 'cold', 'urti', 'rhinitis', 'throat'),
        'diagnosis': 'Acute Upper Respiratory Tract Infection (URTI)',
        'meds': [
            ('Azithromycin 500', '1-0-0', '3 days', 'After food'),
            ('Cetirizine 10', '0-0-1', '5 days', 'At bedtime'),
            ('Ambroxol', '1-0-1', '5 days', 'After meals'),
        ],
        'advice': 'Warm saline gargles twice daily, steam inhalation, avoid cold beverages.',
    },
    {
        'keywords': ('gastritis', 'acidity', 'epigastric', 'reflux', 'heartburn', 'nausea'),
        'diagnosis': 'Acute Gastritis / Acid Peptic Disease',
        'meds': [
            ('Pantoprazole 40', '1-0-0', '14 days', '30 mins before breakfast'),
            ('Domperidone', '1-0-1', '5 days', 'Before meals'),
        ],
        'advice': 'Avoid spicy/oily foods, eat small frequent meals, avoid NSAIDs.',
    },
    {
        'keywords': ('hypertension', 'bp', 'blood pressure', 'htn'),
        'diagnosis': 'Essential Hypertension',
        'meds': [
            ('Amlodipine 5', '1-0-0', '30 days', 'Morning'),
            ('Telmisartan 40', '1-0-0', '30 days', 'Morning'),
        ],
        'advice': 'Low-salt diet (<5g/day), home BP monitoring twice weekly, regular brisk walk.',
    },
    {
        'keywords': ('diabetes', 'sugar', 'hyperglycemia', 'hba1c'),
        'diagnosis': 'Type 2 Diabetes Mellitus',
        'meds': [
            ('Metformin 500', '1-0-1', '30 days', 'After meals'),
        ],
        'advice': 'Low-glycemic diet, 30 mins daily exercise, fasting & PP blood sugar review in 4 weeks.',
    },
    {
        'keywords': ('uti', 'burning micturition', 'dysuria', 'urine'),
        'diagnosis': 'Acute Urinary Tract Infection (UTI)',
        'meds': [
            ('Nitrofurantoin 100', '1-0-1', '5 days', 'After food'),
            ('Paracetamol 500', '1-0-1', '3 days', 'SOS for discomfort'),
        ],
        'advice': 'Drink 2.5-3L water daily, complete full antibiotic course, urine culture if symptoms persist.',
    },
]


def _query_diseases(q='', limit=10):
    """Search the imported QuyenAnhDE/Diseases_Symptoms FTS5 table."""
    q = (q or '').strip()
    limit = max(1, min(int(limit or 10), 30))
    tokens = [t for t in _re_app.findall(r'[A-Za-z0-9]+', q) if len(t) >= 2]
    try:
        if tokens:
            fts_expr = ' '.join(f'{t}*' for t in tokens[:6])
            rows = db.session.execute(
                text('''
                    SELECT d.id, d.code, d.name, d.symptoms, d.treatments
                    FROM disease_symptom_fts fts
                    JOIN disease_symptom d ON d.id = fts.rowid
                    WHERE disease_symptom_fts MATCH :fts
                    ORDER BY bm25(disease_symptom_fts)
                    LIMIT :lim
                '''),
                {'fts': fts_expr, 'lim': limit},
            ).mappings().all()
        else:
            rows = db.session.execute(
                text('SELECT id, code, name, symptoms, treatments FROM disease_symptom LIMIT :lim'),
                {'lim': limit},
            ).mappings().all()
        return [dict(r) for r in rows]
    except Exception:
        return []


@app.route('/api/diseases/search')
def api_diseases_search():
    """Live FTS5 search over the 400 Diseases_Symptoms dataset."""
    q = (request.args.get('q') or '').strip()
    try:
        limit = int(request.args.get('limit', 10))
    except (TypeError, ValueError):
        limit = 10
    return jsonify({'query': q, 'results': _query_diseases(q=q, limit=limit)})


def _query_medical_knowledge(q='', entry_type='', limit=10):
    """Search the imported QuyenAnhDE/Concat_medical FTS5 table."""
    q = (q or '').strip()
    limit = max(1, min(int(limit or 10), 30))
    tokens = [t for t in _re_app.findall(r'[A-Za-z0-9]+', q) if len(t) >= 2]
    try:
        if tokens:
            fts_expr = ' '.join(f'{t}*' for t in tokens[:6])
            sql = '''
                SELECT mk.id, mk.topic, mk.entry_type, mk.treatment, mk.context
                FROM medical_knowledge_fts fts
                JOIN medical_knowledge mk ON mk.id = fts.rowid
                WHERE medical_knowledge_fts MATCH :fts
            '''
            params = {'fts': fts_expr, 'lim': limit}
            if entry_type in ('symptoms', 'condition'):
                sql += ' AND mk.entry_type = :etype'
                params['etype'] = entry_type
            sql += ' ORDER BY bm25(medical_knowledge_fts) LIMIT :lim'
            rows = db.session.execute(text(sql), params).mappings().all()
        else:
            sql = 'SELECT id, topic, entry_type, treatment, context FROM medical_knowledge'
            params = {'lim': limit}
            if entry_type in ('symptoms', 'condition'):
                sql += ' WHERE entry_type = :etype'
                params['etype'] = entry_type
            sql += ' LIMIT :lim'
            rows = db.session.execute(text(sql), params).mappings().all()
        return [dict(r) for r in rows]
    except Exception:
        return []


@app.route('/api/medical-knowledge/search')
def api_medical_knowledge_search():
    """Live FTS5 search over the 4,029 Concat_medical symptoms/conditions/treatments."""
    q = (request.args.get('q') or '').strip()
    entry_type = (request.args.get('type') or '').strip().lower()
    try:
        limit = int(request.args.get('limit', 10))
    except (TypeError, ValueError):
        limit = 10
    results = _query_medical_knowledge(q=q, entry_type=entry_type, limit=limit)
    return jsonify({'query': q, 'results': results})


@app.route('/api/prescriptions/ai-suggest', methods=['POST'])
@roles_required(ROLE_DOCTOR)
def api_prescriptions_ai_suggest():
    """Smart clinical autocomplete using Concat_medical knowledge base + Indian Medicine Dataset."""
    data = request.get_json(silent=True) or {}
    text_blob = ' '.join([
        str(data.get('symptoms') or ''),
        str(data.get('diagnosis') or ''),
        str(data.get('query') or ''),
    ]).strip()
    lower_blob = text_blob.lower()

    disease_hits = _query_diseases(text_blob, limit=3) if text_blob else []
    kb_hits = _query_medical_knowledge(text_blob, limit=3) if text_blob else []
    cond_hits = _query_medical_knowledge(text_blob, entry_type='condition', limit=2) if text_blob else []

    matched = None
    for proto in _AI_CLINICAL_PROTOCOLS:
        if any(kw in lower_blob for kw in proto['keywords']):
            matched = proto
            break

    suggested_diagnosis = (
        (disease_hits[0]['name'] if disease_hits else None)
        or (cond_hits[0]['topic'] if cond_hits else None)
        or (matched['diagnosis'] if matched else None)
        or (kb_hits[0]['topic'] if kb_hits else 'Clinical Assessment Required')
    )
    advice = (
        (disease_hits[0]['treatments'] if disease_hits else None)
        or (kb_hits[0]['treatment'] if kb_hits else None)
        or (matched['advice'] if matched else 'Supportive care and clinical follow-up.')
    )

    suggested_meds = []
    if matched:
        for search_term, dosage, duration, notes in matched['meds']:
            meds, _, _, _ = _query_medicines(q=search_term, per_page=1)
            med_name = meds[0].name if meds else search_term
            suggested_meds.append({
                'medication': med_name,
                'dosage': dosage,
                'duration': duration,
                'notes': notes,
            })

    return jsonify({
        'suggested_diagnosis': suggested_diagnosis,
        'medications': suggested_meds,
        'advice': advice,
        'knowledge_matches': kb_hits,
    })


@app.route('/api/prescriptions/<int:rx_id>', methods=['GET'])
@roles_required(ROLE_DOCTOR, ROLE_PATIENT, ROLE_PHARMACY)
def api_get_prescription(rx_id):
    """GET /api/prescriptions/<id>  â€” fetch one prescription."""
    rx = db.session.get(Prescription, rx_id)
    if not rx:
        return jsonify({'error': 'Not found'}), 404
    # Doctors see only their own; patients see only theirs; pharmacy sees all
    if g.user.role == ROLE_DOCTOR   and rx.doctor_id  != g.user.id:
        return jsonify({'error': 'Forbidden'}), 403
    if g.user.role == ROLE_PATIENT  and rx.patient_email != g.user.email:
        return jsonify({'error': 'Forbidden'}), 403
    return jsonify(rx.to_dict())


@app.route('/api/prescriptions/<int:rx_id>', methods=['PATCH'])
@roles_required(ROLE_DOCTOR, ROLE_PHARMACY)
def api_update_prescription(rx_id):
    """PATCH /api/prescriptions/<id>  â€” update status or fields."""
    rx = db.session.get(Prescription, rx_id)
    if not rx:
        return jsonify({'error': 'Not found'}), 404
    if g.user.role == ROLE_DOCTOR and rx.doctor_id != g.user.id:
        return jsonify({'error': 'Forbidden'}), 403

    data = request.get_json(silent=True) or request.form
    allowed_statuses = {'Pending', 'Filled', 'Completed', 'Cancelled'}

    # Enforce configurable Rx Edit Window for doctor edits to clinical fields
    content_fields = [f for f in ('dosage', 'duration', 'notes', 'medication') if f in data]
    if g.user.role == ROLE_DOCTOR and content_fields:
        settings = _get_or_create_clinic_settings()
        window_hours = int(settings.rx_edit_window_hours or 12)
        if window_hours > 0 and rx.created_at:
            age_hours = (datetime.datetime.utcnow() - rx.created_at).total_seconds() / 3600.0
            if age_hours > window_hours:
                return jsonify({
                    'error': f'Rx edit window ({window_hours}h) has expired for this prescription.'
                }), 403

    if 'status' in data and data['status'] in allowed_statuses:
        rx.status = data['status']
    for field in content_fields:
        setattr(rx, field, data[field])
    db.session.commit()
    log_action('Prescription.update', f'Rx #{rx_id} → {rx.status}')
    return jsonify(rx.to_dict())


@app.route('/api/prescriptions/<int:rx_id>', methods=['DELETE'])
@roles_required(ROLE_DOCTOR)
def api_delete_prescription(rx_id):
    """DELETE /api/prescriptions/<id>  â€” doctor can delete own prescriptions."""
    rx = db.session.get(Prescription, rx_id)
    if not rx:
        return jsonify({'error': 'Not found'}), 404
    if rx.doctor_id != g.user.id:
        return jsonify({'error': 'Forbidden'}), 403
    db.session.delete(rx)
    db.session.commit()
    log_action('Prescription.delete', f'Rx #{rx_id} deleted')
    return jsonify({'deleted': rx_id})


# â”€â”€ Lab Order CRUD API â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@app.route('/api/lab-orders', methods=['GET'])
@roles_required(ROLE_DOCTOR, ROLE_PATHOLOGY)
def api_list_lab_orders():
    """GET /api/lab-orders  â€” doctor sees own orders; pathology sees all."""
    query = LabOrder.query
    if g.user.role == ROLE_DOCTOR:
        query = query.filter_by(doctor_id=g.user.id)
    orders = query.order_by(LabOrder.ordered_at.desc()).all()
    return jsonify([o.to_dict() for o in orders])


@app.route('/api/lab-orders', methods=['POST'])
@roles_required(ROLE_DOCTOR)
def api_create_lab_order():
    """POST /api/lab-orders  â€” doctor creates a lab requisition."""
    data = request.get_json(silent=True) or request.form
    patient_name = (data.get('patient_name') or '').strip()
    test         = (data.get('test')         or '').strip()
    if not patient_name or not test:
        return jsonify({'error': 'patient_name and test are required'}), 400

    # Generate sequential order_ref
    last = LabOrder.query.order_by(LabOrder.id.desc()).first()
    next_num = (last.id + 1) if last else 1001
    order_ref = f'LAB-{next_num}'

    order = LabOrder(
        order_ref    = order_ref,
        doctor_id    = g.user.id,
        patient_name = patient_name,
        test         = test,
        priority     = data.get('priority', 'Routine'),
        notes        = (data.get('notes') or '').strip() or None,
        status       = 'Sample received',
    )
    db.session.add(order)
    db.session.commit()
    log_action('LabOrder.create', f'{order_ref} for {patient_name}')
    return jsonify(order.to_dict()), 201


@app.route('/api/lab-orders/<int:order_id>', methods=['PATCH'])
@roles_required(ROLE_DOCTOR, ROLE_PATHOLOGY)
def api_update_lab_order(order_id):
    """PATCH /api/lab-orders/<id>  â€” update status or notes."""
    order = db.session.get(LabOrder, order_id)
    if not order:
        return jsonify({'error': 'Not found'}), 404
    if g.user.role == ROLE_DOCTOR and order.doctor_id != g.user.id:
        return jsonify({'error': 'Forbidden'}), 403

    data = request.get_json(silent=True) or request.form
    allowed = {'Sample received', 'Processing', 'Report ready', 'Cancelled'}
    if 'status' in data and data['status'] in allowed:
        order.status = data['status']
    if 'notes' in data:
        order.notes = data['notes']
    db.session.commit()
    log_action('LabOrder.update', f'{order.order_ref} â†’ {order.status}')
    return jsonify(order.to_dict())


@app.route('/api/lab-orders/<int:order_id>', methods=['DELETE'])
@roles_required(ROLE_DOCTOR)
def api_delete_lab_order(order_id):
    """DELETE /api/lab-orders/<id>  â€” doctor cancels own order."""
    order = db.session.get(LabOrder, order_id)
    if not order:
        return jsonify({'error': 'Not found'}), 404
    if order.doctor_id != g.user.id:
        return jsonify({'error': 'Forbidden'}), 403
    db.session.delete(order)
    db.session.commit()
    log_action('LabOrder.delete', f'{order.order_ref} deleted')
    return jsonify({'deleted': order_id})

# ----------------------------------------------------------------------
# PATIENT PAGES
@app.route('/patient-prescriptions')
@roles_required(ROLE_PATIENT)
def patient_prescriptions():
    my_rx = (Prescription.query
             .filter_by(patient_email=g.user.email)
             .order_by(Prescription.created_at.desc())
             .all())
    return render_template('patient_prescriptions.html',
                           prescriptions=[p.to_dict() for p in my_rx])


# ----------------------------------------------------------------------
# PHARMACY (Clinic / Hospital) PAGES
@app.route('/pharmacy-prescriptions')
@roles_required(ROLE_PHARMACY)
def pharmacy_prescriptions():
    all_rx = (Prescription.query
              .order_by(Prescription.created_at.desc())
              .all())
    return render_template('pharmacy_prescriptions.html',
                           prescriptions=[p.to_dict() for p in all_rx])

# ----------------------------------------------------------------------
# OTHER PAGES (unchanged)
def _patient_prescription_query(patient):
    """All prescriptions linked to a patient by id, email, or legacy name."""
    conditions = [Prescription.patient_id == patient.id]
    if patient.email:
        conditions.append(func.lower(Prescription.patient_email) == patient.email.lower())
    conditions.append(and_(
        or_(Prescription.patient_email.is_(None), Prescription.patient_email == ''),
        func.lower(Prescription.patient_name) == patient.name.lower(),
    ))
    return Prescription.query.filter(or_(*conditions))


def _patient_lab_query(patient):
    return LabOrder.query.filter(func.lower(LabOrder.patient_name) == patient.name.lower())


def _patient_note_query(patient):
    conditions = [func.lower(ClinicalNote.patient_name) == patient.name.lower()]
    if patient.email:
        conditions.append(func.lower(ClinicalNote.patient_email) == patient.email.lower())
    return ClinicalNote.query.filter(or_(*conditions))


def _patient_ipd_admissions(patient):
    conditions = [func.lower(IpdAdmission.patient_name) == patient.name.lower()]
    if patient.email:
        conditions.append(func.lower(IpdAdmission.patient_email) == patient.email.lower())
    return (
        IpdAdmission.query
        .filter(or_(*conditions))
        .order_by(IpdAdmission.admitted_at.desc())
        .all()
    )


def _collect_patient_vitals(patient, admissions=None):
    """Return merged clinic + IPD vitals for a patient, newest first."""
    if admissions is None:
        admissions = _patient_ipd_admissions(patient)

    entries = []
    rows = (
        PatientVital.query
        .filter_by(patient_id=patient.id)
        .order_by(PatientVital.recorded_at.desc())
        .all()
    )
    for row in rows:
        entry = row.to_dict()
        entry['source'] = 'Clinic visit'
        entry['is_ipd'] = False
        entries.append(entry)

    for adm in admissions:
        for idx, vit in enumerate(adm.vitals_log or []):
            if not isinstance(vit, dict):
                continue
            entries.append({
                'id': f'ipd-{adm.id}-{idx}',
                'recorded_at': vit.get('recorded_at') or adm.admitted_at.strftime('%Y-%m-%d %H:%M'),
                'bp': vit.get('bp') or '',
                'hr': vit.get('hr') or '',
                'temp': vit.get('temp') or '',
                'spo2': vit.get('spo2') or '',
                'weight': vit.get('weight') or '',
                'height': vit.get('height') or '',
                'notes': vit.get('notes') or '',
                'recorded_by': adm.doctor.name if adm.doctor else '',
                'source': f'IPD · {adm.admission_ref} · {adm.ward}/{adm.bed_no}',
                'is_ipd': True,
            })

    entries.sort(key=lambda e: e.get('recorded_at') or '', reverse=True)
    return entries


def _parse_metric_number(raw):
    match = _re_app.search(r'\d+(?:\.\d+)?', str(raw or ''))
    return float(match.group(0)) if match else None


def _latest_vital_values(vitals):
    """Pick the most recent non-empty reading for each vital sign."""
    latest = {key: '' for key in ('bp', 'hr', 'temp', 'spo2', 'weight', 'height')}
    for key in latest:
        for entry in vitals:
            val = (entry.get(key) or '').strip()
            if val:
                latest[key] = val
                break

    bmi = None
    weight = _parse_metric_number(latest.get('weight'))
    height = _parse_metric_number(latest.get('height'))
    if weight and height:
        height_m = height / 100.0 if height > 3 else height
        if 0.5 <= height_m <= 2.5 and 1 <= weight <= 500:
            bmi = round(weight / (height_m * height_m), 1)
    latest['bmi'] = str(bmi) if bmi else ''
    latest['recorded_at'] = vitals[0].get('recorded_at') if vitals else ''
    return latest


def _patient_directory_summary(patient):
    """Compact overview shown in the workspace patient directory."""
    admissions = _patient_ipd_admissions(patient)
    vitals = _collect_patient_vitals(patient, admissions)
    latest = _latest_vital_values(vitals)
    lab_q = _patient_lab_query(patient)
    lab_total = lab_q.count()
    lab_ready = lab_q.filter(LabOrder.status == 'Report ready').count()
    rx_total = _patient_prescription_query(patient).count()
    return {
        'latest_vitals': latest,
        'vitals_count': len(vitals),
        'lab_total': lab_total,
        'lab_ready': lab_ready,
        'rx_total': rx_total,
    }


def _build_patient_dashboard_context(patient):
    admissions = _patient_ipd_admissions(patient)
    vitals = _collect_patient_vitals(patient, admissions)
    latest_vitals = _latest_vital_values(vitals)

    prescriptions = (
        _patient_prescription_query(patient)
        .order_by(Prescription.created_at.desc())
        .all()
    )
    lab_orders = (
        _patient_lab_query(patient)
        .order_by(LabOrder.ordered_at.desc())
        .all()
    )
    clinical_notes = (
        _patient_note_query(patient)
        .order_by(ClinicalNote.created_at.desc())
        .all()
    )
    appointments = (
        Appointment.query
        .filter_by(patient_id=patient.id)
        .order_by(Appointment.appointment_date.desc())
        .all()
    )
    prom_responses = (
        PromResponse.query
        .filter_by(patient_id=patient.id)
        .order_by(PromResponse.submitted_at.desc())
        .limit(10)
        .all()
    )
    reminders_q = MedicationReminder.query.filter_by(patient_id=patient.id)
    reminder_total = reminders_q.count()
    reminder_taken = reminders_q.filter_by(taken=True).count()

    invoice_conditions = [PharmacyInvoice.patient_id == patient.id]
    if patient.phone:
        invoice_conditions.append(and_(
            PharmacyInvoice.patient_id.is_(None),
            PharmacyInvoice.patient_phone == patient.phone,
        ))
    invoice_conditions.append(and_(
        PharmacyInvoice.patient_id.is_(None),
        func.lower(PharmacyInvoice.patient_name) == patient.name.lower(),
    ))
    pharmacy_invoices = (
        PharmacyInvoice.query
        .filter(or_(*invoice_conditions))
        .order_by(PharmacyInvoice.created_at.desc())
        .all()
    )
    pharmacy_invoice_dicts = [inv.to_dict() for inv in pharmacy_invoices]
    pharmacy_total = round(sum(i['grand_total'] for i in pharmacy_invoice_dicts), 2)

    lab_dicts = [l.to_dict() for l in lab_orders]
    prescription_dicts = [p.to_dict() for p in prescriptions]
    appointment_dicts = [a.to_dict() for a in appointments]

    lab_ready = sum(1 for l in lab_dicts if (l.get('status') or '').lower() == 'report ready')
    active_rx = sum(
        1 for rx in prescription_dicts
        if (rx.get('status') or '').lower() in ('pending', 'filled')
    )
    upcoming_appts = sum(
        1 for ap in appointment_dicts
        if (ap.get('status') or '').lower() not in ('completed', 'cancelled')
    )

    return {
        'patient': _serialize_patient(patient),
        'prescriptions': prescription_dicts,
        'lab_orders': lab_dicts,
        'clinical_notes': [n.to_dict() for n in clinical_notes],
        'appointments': appointment_dicts,
        'admissions': [a.to_dict() for a in admissions],
        'vitals': vitals,
        'latest_vitals': latest_vitals,
        'prom_responses': [p.to_dict() for p in prom_responses],
        'pharmacy_invoices': pharmacy_invoice_dicts,
        'adherence': {
            'total': reminder_total,
            'taken': reminder_taken,
            'rate': round((reminder_taken / reminder_total) * 100) if reminder_total else None,
        },
        'summary': {
            'vitals_count': len(vitals),
            'lab_total': len(lab_dicts),
            'lab_ready': lab_ready,
            'rx_total': len(prescription_dicts),
            'active_rx': active_rx,
            'appointments_total': len(appointment_dicts),
            'upcoming_appts': upcoming_appts,
            'notes_total': len(clinical_notes),
            'billing_total': len(pharmacy_invoice_dicts),
            'billing_amount': pharmacy_total,
        },
        'generated_at': datetime.datetime.utcnow(),
    }


@app.route('/patients/<int:patient_id>/dashboard')
@roles_required(ROLE_DOCTOR, ROLE_ADMIN, ROLE_PHARMACY)
def patient_dashboard(patient_id):
    """Complete patient dashboard: vitals, labs, prescriptions, billing & history."""
    patient = db.session.get(User, patient_id)
    if not patient or patient.role != ROLE_PATIENT:
        abort(404)
    return render_template('patient_dashboard.html', **_build_patient_dashboard_context(patient))


@app.route('/patients/<int:patient_id>/history')
@roles_required(ROLE_DOCTOR, ROLE_ADMIN, ROLE_PHARMACY)
def patient_history(patient_id):
    """Legacy alias for the patient dashboard."""
    patient = db.session.get(User, patient_id)
    if not patient or patient.role != ROLE_PATIENT:
        abort(404)
    return render_template('patient_dashboard.html', **_build_patient_dashboard_context(patient))


@app.route('/api/patients/<int:patient_id>/vitals', methods=['GET'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN, ROLE_PHARMACY)
def api_patient_vitals_list(patient_id):
    patient = db.session.get(User, patient_id)
    if not patient or patient.role != ROLE_PATIENT:
        return jsonify({'error': 'Patient not found'}), 404
    admissions = _patient_ipd_admissions(patient)
    vitals = _collect_patient_vitals(patient, admissions)
    return jsonify({
        'patient': _serialize_patient(patient),
        'vitals': vitals,
        'latest': _latest_vital_values(vitals),
    })


@app.route('/api/patients/<int:patient_id>/vitals', methods=['POST'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN)
def api_patient_vitals_create(patient_id):
    patient = db.session.get(User, patient_id)
    if not patient or patient.role != ROLE_PATIENT:
        return jsonify({'error': 'Patient not found'}), 404

    data = request.get_json(silent=True) or request.form
    values = {
        'bp': str(data.get('bp') or '').strip()[:30],
        'hr': str(data.get('hr') or '').strip()[:20],
        'temp': str(data.get('temp') or '').strip()[:20],
        'spo2': str(data.get('spo2') or '').strip()[:20],
        'weight': str(data.get('weight') or '').strip()[:20],
        'height': str(data.get('height') or '').strip()[:20],
        'notes': str(data.get('notes') or '').strip()[:1000],
    }
    if not any(values[k] for k in ('bp', 'hr', 'temp', 'spo2', 'weight', 'height')):
        return jsonify({'error': 'Provide at least one vital reading (BP, heart rate, temperature, SpO2, weight, or height).'}), 400

    vital = PatientVital(
        patient_id=patient.id,
        recorded_by=g.user.id,
        **values,
    )
    db.session.add(vital)
    db.session.commit()
    log_action('PatientVital.create', f'Vitals recorded for {patient.name} (#{patient.id})')
    return jsonify({
        'message': 'Vitals recorded successfully.',
        'vital': vital.to_dict(),
    }), 201


@app.route('/workspace')
@roles_required(ROLE_DOCTOR)
def workspace():
    # Fetch comprehensive clinic data
    appointments = Appointment.query.filter_by(provider_id=g.user.id).order_by(Appointment.appointment_date.desc()).all()
    lab_orders = LabOrder.query.filter_by(doctor_id=g.user.id).order_by(LabOrder.ordered_at.desc()).all()
    prescriptions = Prescription.query.filter_by(doctor_id=g.user.id).order_by(Prescription.created_at.desc()).all()
    patients = User.query.filter_by(role=ROLE_PATIENT).order_by(User.name.asc()).all()
    
    patient_rows = []
    for p in patients:
        row = _serialize_patient(p)
        row.update(_patient_directory_summary(p))
        patient_rows.append(row)

    context = {
        'user': g.user,
        'appointments': appointments,
        'lab_orders': lab_orders,
        'prescriptions': prescriptions,
        'patients': patient_rows,
    }
    return render_template('workspace.html', **context)

def _serialize_queue_appointment(appt):
    """Compact appointment payload used by the live queue UI."""
    return {
        'id':        appt.id,
        'time':      appt.appointment_date.strftime('%H:%M') if appt.appointment_date else '',
        'date':      appt.appointment_date.strftime('%Y-%m-%d') if appt.appointment_date else '',
        'type':      (appt.appt_type or 'virtual').strip() or 'virtual',
        'reason':    appt.reason or '',
        'status':    appt.status or 'scheduled',
        'patient_name': appt.patient.name if appt.patient else 'Unknown',
    }


def _build_queue_data(doctor_id):
    """Build today's queue with linked prescription + billing context."""
    today = datetime.datetime.now().date()
    today_start = datetime.datetime.combine(today, datetime.time.min)
    today_end = datetime.datetime.combine(today, datetime.time.max)

    appointments = Appointment.query.filter(
        Appointment.provider_id == doctor_id,
        Appointment.appointment_date >= today_start,
        Appointment.appointment_date <= today_end,
    ).order_by(Appointment.appointment_date.asc()).all()

    queue_data = []
    providers = ['BlueCross BlueShield', 'Aetna', 'Cigna', 'UnitedHealthcare', 'Medicare']

    for appt in appointments:
        patient_name = appt.patient.name if appt.patient else 'Unknown'

        rx = Prescription.query.filter(
            Prescription.patient_name == patient_name,
            Prescription.doctor_id == doctor_id,
        ).order_by(Prescription.created_at.desc()).first()

        # Stable mock billing data derived from the patient id
        pid = appt.patient_id if appt.patient_id else 0
        insurance = providers[pid % len(providers)]
        copay = 25 if (pid % 2 == 0) else 50
        billing_status = 'Cleared' if copay == 25 else 'Pending Copay'

        queue_data.append({
            'appointment': _serialize_queue_appointment(appt),
            'patient_name': patient_name,
            'insurance': {
                'provider': insurance,
                'policy_id': f'POL-{10000 + pid}',
                'copay': copay,
                'billing_status': billing_status,
            },
            'prescription': rx.to_dict() if rx else None,
        })

    return queue_data


@app.route('/queue')
@roles_required(ROLE_DOCTOR)
def queue_dashboard():
    return render_template(
        'queue-dashboard.html',
        user=g.user,
        queue_data=_build_queue_data(g.user.id),
    )


@app.route('/api/queue/live')
@roles_required(ROLE_DOCTOR)
def api_queue_live():
    """Polling endpoint that powers real-time sync on the Live Queue page."""
    try:
        # Touch the database explicitly so connection failures are reported.
        db.session.execute(text('SELECT 1'))
        queue_data = _build_queue_data(g.user.id)
        response = jsonify({
            'ok': True,
            'database': 'connected',
            'queue': queue_data,
            'count': len(queue_data),
            'generated_at': datetime.datetime.utcnow().strftime('%H:%M:%S'),
        })
        response.headers['Cache-Control'] = 'no-store, max-age=0'
        return response
    except Exception as exc:
        db.session.rollback()
        app.logger.exception('Live queue sync failed: %s', exc)
        return jsonify({
            'ok': False,
            'database': 'disconnected',
            'error': 'Database unavailable. Retrying…',
        }), 503


# ══════════════════════════════════════════════════════════════════════════════
# SECURE MESSAGING
# ══════════════════════════════════════════════════════════════════════════════

@app.route('/messaging')
@roles_required(ROLE_PATIENT, ROLE_DOCTOR, ROLE_PHARMACY, ROLE_PATHOLOGY, ROLE_ADMIN)
def secure_messaging():
    return render_template('secure_messaging.html', user=g.user)


@app.route('/api/messaging/contacts', methods=['GET'])
@roles_required(ROLE_PATIENT, ROLE_DOCTOR, ROLE_PHARMACY, ROLE_PATHOLOGY, ROLE_ADMIN)
def api_messaging_contacts():
    q = (request.args.get('q') or '').strip().lower()
    query = User.query.filter(User.id != g.user.id, User.role != ROLE_PENDING)
    if g.user.role == ROLE_PATIENT:
        query = query.filter(User.role.in_([ROLE_DOCTOR, ROLE_PHARMACY, ROLE_PATHOLOGY]))
    users = query.order_by(User.name.asc()).limit(100).all()
    if q:
        users = [
            u for u in users
            if q in (u.name or '').lower()
            or q in (u.role or '').lower()
            or q in (u.organization or '').lower()
        ]
    return jsonify([
        {
            'id':           u.id,
            'name':         u.name,
            'role':         u.role,
            'organization': u.organization or '',
        }
        for u in users
    ])


@app.route('/api/messaging/conversations', methods=['GET'])
@roles_required(ROLE_PATIENT, ROLE_DOCTOR, ROLE_PHARMACY, ROLE_PATHOLOGY, ROLE_ADMIN)
def api_list_conversations():
    convs = (Conversation.query
             .filter((Conversation.patient_id == g.user.id) | (Conversation.provider_id == g.user.id))
             .order_by(Conversation.updated_at.desc())
             .all())

    result = []
    for c in convs:
        last = c.last_message_dict()
        peer = c.provider if c.patient_id == g.user.id else c.patient
        unread = c.messages.filter(Message.sender_id != g.user.id, Message.read == False).count()
        result.append({
            'id':                c.id,
            'peer_id':           peer.id if peer else None,
            'peer_name':         peer.name if peer else 'Care Team',
            'peer_role':         peer.role if peer else '',
            'provider_name':     c.provider.name if c.provider else '',
            'patient_name':      c.patient.name if c.patient else '',
            'last_message':      last['text'],
            'last_message_time': last['time'],
            'unread_count':      unread,
        })
    return jsonify(result)


@app.route('/api/messaging/conversations', methods=['POST'])
@roles_required(ROLE_PATIENT, ROLE_DOCTOR, ROLE_PHARMACY, ROLE_PATHOLOGY, ROLE_ADMIN)
def api_create_conversation():
    data         = request.get_json(silent=True) or {}
    recipient_id = data.get('recipient_id') or data.get('provider_id')
    if not recipient_id:
        return jsonify({'error': 'recipient_id required'}), 400
    try:
        recipient_id = int(recipient_id)
    except (TypeError, ValueError):
        return jsonify({'error': 'Invalid recipient_id'}), 400

    if recipient_id == g.user.id:
        return jsonify({'error': 'Cannot start a conversation with yourself'}), 400

    recipient = db.session.get(User, recipient_id)
    if not recipient:
        return jsonify({'error': 'Recipient not found'}), 404

    if g.user.role == ROLE_PATIENT:
        patient_id, provider_id = g.user.id, recipient.id
    elif recipient.role == ROLE_PATIENT:
        patient_id, provider_id = recipient.id, g.user.id
    else:
        a, b = sorted([g.user.id, recipient.id])
        patient_id, provider_id = a, b

    existing = Conversation.query.filter_by(
        patient_id=patient_id, provider_id=provider_id).first()
    if existing:
        return jsonify({'id': existing.id}), 200
    conv = Conversation(patient_id=patient_id, provider_id=provider_id)
    db.session.add(conv)
    db.session.commit()
    return jsonify({'id': conv.id}), 201


@app.route('/api/messaging/conversations/<int:conv_id>', methods=['GET'])
@roles_required(ROLE_PATIENT, ROLE_DOCTOR, ROLE_PHARMACY, ROLE_PATHOLOGY, ROLE_ADMIN)
def api_get_conversation(conv_id):
    conv = db.session.get(Conversation, conv_id)
    if not conv:
        return jsonify({'error': 'Not found'}), 404
    if g.user.id not in (conv.patient_id, conv.provider_id):
        return jsonify({'error': 'Forbidden'}), 403
    # Mark incoming messages as read
    Message.query.filter(
        Message.conversation_id == conv.id,
        Message.sender_id != g.user.id,
        Message.read == False,
    ).update({'read': True})
    db.session.commit()
    peer = conv.provider if conv.patient_id == g.user.id else conv.patient
    msgs = []
    for m in conv.messages:
        d = m.to_dict()
        d['is_mine'] = (m.sender_id == g.user.id)
        msgs.append(d)
    return jsonify({
        'id':              conv.id,
        'peer_name':       peer.name if peer else 'Care Team',
        'peer_role':       peer.role if peer else '',
        'provider_name':   conv.provider.name if conv.provider else '',
        'patient_name':    conv.patient.name if conv.patient else '',
        'current_user_id': g.user.id,
        'messages':        msgs,
    })


@app.route('/api/messaging/send', methods=['POST'])
@roles_required(ROLE_PATIENT, ROLE_DOCTOR, ROLE_PHARMACY, ROLE_PATHOLOGY, ROLE_ADMIN)
def api_send_message():
    data    = request.get_json(silent=True) or {}
    conv_id = data.get('conversationId')
    content = (data.get('content') or '').strip()
    if not conv_id or not content:
        return jsonify({'error': 'conversationId and content required'}), 400
    conv = db.session.get(Conversation, conv_id)
    if not conv or g.user.id not in (conv.patient_id, conv.provider_id):
        return jsonify({'error': 'Forbidden'}), 403
    role = 'patient' if g.user.id == conv.patient_id else 'provider'
    msg  = Message(conversation_id=conv_id, sender_id=g.user.id,
                   sender_role=role, content=content)
    conv.updated_at = datetime.datetime.utcnow()
    db.session.add(msg)
    db.session.commit()
    d = msg.to_dict()
    d['is_mine'] = True
    return jsonify(d), 201


# ══════════════════════════════════════════════════════════════════════════════
# APPOINTMENT SCHEDULING
# ══════════════════════════════════════════════════════════════════════════════

@app.route('/appointments')
@roles_required(ROLE_PATIENT, ROLE_DOCTOR)
def appointment_scheduling():
    providers = User.query.filter_by(role=ROLE_DOCTOR).all()
    return render_template('appointment_scheduling.html',
                           user=g.user, providers=providers)


@app.route('/api/appointments/slots', methods=['GET'])
@roles_required(ROLE_PATIENT, ROLE_DOCTOR)
def api_appointment_slots():
    """Return available 30-min slots for a provider on a given date."""
    date_str    = (request.args.get('date') or '').strip()
    provider_id = request.args.get('provider_id')
    try:
        day = datetime.date.fromisoformat(date_str[:10])
    except (ValueError, TypeError):
        day = datetime.datetime.utcnow().date()

    # All slots 09:00–17:00 in 30-min increments
    all_slots = []
    t = datetime.datetime.combine(day, datetime.time(9, 0))
    end = datetime.datetime.combine(day, datetime.time(17, 0))
    while t < end:
        all_slots.append(t)
        t += datetime.timedelta(minutes=30)

    # Find booked slots
    booked = set()
    if provider_id:
        try:
            pid = int(provider_id)
            day_start = datetime.datetime.combine(day, datetime.time.min)
            day_end = day_start + datetime.timedelta(days=1)
            appts = Appointment.query.filter(
                Appointment.provider_id == pid,
                Appointment.appointment_date >= day_start,
                Appointment.appointment_date < day_end,
                Appointment.status != 'cancelled',
            ).all()
            booked = {a.appointment_date.strftime('%H:%M') for a in appts}
        except (TypeError, ValueError):
            pass

    return jsonify([{
        'time':   s.strftime('%H:%M'),
        'booked': s.strftime('%H:%M') in booked,
    } for s in all_slots])


@app.route('/api/appointments/book', methods=['POST'])
@roles_required(ROLE_PATIENT)
def api_book_appointment():
    data        = request.get_json(silent=True) or {}
    provider_id = data.get('providerId')
    date_str    = (data.get('date') or '').strip()
    time_str    = (data.get('time') or '').strip()
    appt_type   = data.get('type', 'virtual')
    reason      = (data.get('reason') or '').strip()

    if not provider_id or not date_str or not time_str:
        return jsonify({'error': 'providerId, date, and time are required'}), 400

    try:
        pid = int(provider_id)
        appt_dt = datetime.datetime.fromisoformat(f"{date_str[:10]}T{time_str}")
    except (ValueError, TypeError):
        return jsonify({'error': 'Invalid providerId or date/time format'}), 400

    conflict = Appointment.query.filter(
        Appointment.provider_id == pid,
        Appointment.appointment_date == appt_dt,
        Appointment.status != 'cancelled',
    ).first()
    if conflict:
        return jsonify({'error': 'That time slot is already booked'}), 409

    room_id = f'room-{uuid.uuid4().hex[:8]}' if appt_type == 'virtual' else None
    appt = Appointment(
        patient_id=g.user.id, provider_id=pid,
        appointment_date=appt_dt, appt_type=appt_type,
        reason=reason, status='scheduled', video_room_id=room_id,
    )
    db.session.add(appt)
    db.session.commit()
    log_action('Appointment.book', f'Appt #{appt.id} on {appt_dt}')
    return jsonify(appt.to_dict()), 201


@app.route('/api/appointments', methods=['GET'])
@roles_required(ROLE_PATIENT, ROLE_DOCTOR)
def api_list_appointments():
    if g.user.role == ROLE_PATIENT:
        appts = Appointment.query.filter_by(patient_id=g.user.id)
    else:
        appts = Appointment.query.filter_by(provider_id=g.user.id)
    appts = appts.order_by(Appointment.appointment_date.asc()).all()
    return jsonify([a.to_dict() for a in appts])


@app.route('/api/appointments/<int:appt_id>', methods=['PATCH'])
@roles_required(ROLE_PATIENT, ROLE_DOCTOR)
def api_update_appointment(appt_id):
    appt = db.session.get(Appointment, appt_id)
    if not appt:
        return jsonify({'error': 'Not found'}), 404
    if g.user.id not in (appt.patient_id, appt.provider_id):
        return jsonify({'error': 'Forbidden'}), 403
    data = request.get_json(silent=True) or {}
    if 'status' in data and data['status'] in ('scheduled', 'completed', 'cancelled', 'no-show'):
        appt.status = data['status']
    db.session.commit()
    return jsonify(appt.to_dict())


# ══════════════════════════════════════════════════════════════════════════════
# MEDICATION ADHERENCE
# ══════════════════════════════════════════════════════════════════════════════

@app.route('/adherence')
@roles_required(ROLE_PATIENT)
def adherence_tracking():
    return render_template('adherence_tracking.html', user=g.user)


@app.route('/api/medications/today', methods=['GET'])
@roles_required(ROLE_PATIENT)
def api_medications_today():
    today = datetime.datetime.utcnow().date()
    reminders = (MedicationReminder.query
                 .filter_by(patient_id=g.user.id, date=today)
                 .order_by(MedicationReminder.scheduled_time.asc())
                 .all())
    return jsonify([r.to_dict() for r in reminders])


@app.route('/api/medications/summary', methods=['GET'])
@roles_required(ROLE_PATIENT)
def api_medications_summary():
    today = datetime.datetime.utcnow().date()
    start_day = today - datetime.timedelta(days=6)
    all_rems = (MedicationReminder.query
                .filter(MedicationReminder.patient_id == g.user.id)
                .all())

    by_date = {}
    total_taken = 0
    for r in all_rems:
        by_date.setdefault(r.date, []).append(r)
        if r.taken:
            total_taken += 1

    week = []
    week_taken = 0
    week_total = 0
    for i in range(7):
        d = start_day + datetime.timedelta(days=i)
        day_rems = by_date.get(d, [])
        taken_cnt = sum(1 for x in day_rems if x.taken)
        total_cnt = len(day_rems)
        week_taken += taken_cnt
        week_total += total_cnt
        if total_cnt == 0:
            status = 'none'
        elif taken_cnt == total_cnt:
            status = 'taken'
        elif d < today:
            status = 'missed'
        else:
            status = 'partial' if taken_cnt > 0 else 'pending'
        week.append({
            'date': d.isoformat(),
            'day': d.strftime('%a'),
            'day_num': d.strftime('%d'),
            'taken': taken_cnt,
            'total': total_cnt,
            'status': status,
            'is_today': d == today,
        })

    streak = 0
    cursor = today
    while True:
        day_rems = by_date.get(cursor, [])
        if day_rems and all(x.taken for x in day_rems):
            streak += 1
            cursor -= datetime.timedelta(days=1)
        elif cursor == today and not day_rems:
            cursor -= datetime.timedelta(days=1)
            continue
        else:
            break

    weekly_pct = round((week_taken / week_total) * 100) if week_total else 0
    return jsonify({
        'week': week,
        'weekly_percentage': weekly_pct,
        'streak_days': streak,
        'points': total_taken * 50,
        'total_taken': total_taken,
    })


@app.route('/api/medications/take', methods=['POST'])
@roles_required(ROLE_PATIENT)
def api_mark_taken():
    data   = request.get_json(silent=True) or {}
    med_id = data.get('medicationId')
    if not med_id:
        return jsonify({'error': 'medicationId required'}), 400
    reminder = db.session.get(MedicationReminder, med_id)
    if not reminder or reminder.patient_id != g.user.id:
        return jsonify({'error': 'Not found'}), 404
    reminder.taken    = True
    reminder.taken_at = datetime.datetime.utcnow()
    db.session.commit()
    return jsonify(reminder.to_dict())


@app.route('/api/medications/reminders', methods=['POST'])
@roles_required(ROLE_PATIENT)
def api_add_reminder():
    data = request.get_json(silent=True) or {}
    name = (data.get('medication_name') or '').strip()
    time_str = data.get('scheduled_time', '09:00')
    if not name:
        return jsonify({'error': 'medication_name required'}), 400
    try:
        h, m = map(int, time_str.split(':'))
        sched = datetime.time(h, m)
    except Exception:
        return jsonify({'error': 'Invalid scheduled_time (expected HH:MM)'}), 400
    reminder = MedicationReminder(
        patient_id=g.user.id,
        medication_name=name,
        dosage=(data.get('dosage') or '').strip(),
        scheduled_time=sched,
        date=datetime.datetime.utcnow().date(),
    )
    db.session.add(reminder)
    db.session.commit()
    return jsonify(reminder.to_dict()), 201


@app.route('/api/medications/reminders/<int:med_id>', methods=['DELETE'])
@roles_required(ROLE_PATIENT)
def api_delete_reminder(med_id):
    reminder = db.session.get(MedicationReminder, med_id)
    if not reminder or reminder.patient_id != g.user.id:
        return jsonify({'error': 'Not found'}), 404
    db.session.delete(reminder)
    db.session.commit()
    return jsonify({'deleted': med_id})


# ══════════════════════════════════════════════════════════════════════════════
# PATIENT-REPORTED OUTCOMES (PROMs)
# ══════════════════════════════════════════════════════════════════════════════

@app.route('/proms')
@roles_required(ROLE_PATIENT)
def proms_questionnaire():
    return render_template('proms_questionnaire.html', user=g.user)


@app.route('/api/proms/submit', methods=['POST'])
@roles_required(ROLE_PATIENT)
def api_proms_submit():
    data      = request.get_json(silent=True) or {}
    responses = data.get('responses', {})
    if not responses:
        return jsonify({'error': 'responses required'}), 400
    score = sum(int(v) for v in responses.values()) / max(len(responses), 1)
    prom  = PromResponse(patient_id=g.user.id, responses=responses, total_score=round(score, 2))
    db.session.add(prom)
    db.session.commit()
    return jsonify(prom.to_dict()), 201


@app.route('/api/proms/history', methods=['GET'])
@roles_required(ROLE_PATIENT)
def api_proms_history():
    history = (PromResponse.query
               .filter_by(patient_id=g.user.id)
               .order_by(PromResponse.submitted_at.asc())
               .all())
    return jsonify({
        'dates':  [p.submitted_at.strftime('%Y-%m-%d') for p in history],
        'scores': [p.total_score for p in history],
        'raw':    [p.to_dict() for p in history],
    })


# ══════════════════════════════════════════════════════════════════════════════
# TELEHEALTH
# ══════════════════════════════════════════════════════════════════════════════

@app.route('/telehealth/<room_id>')
@roles_required(ROLE_PATIENT, ROLE_DOCTOR)
def telehealth(room_id):
    return render_template('telehealth.html', user=g.user, room_id=room_id)


# ══════════════════════════════════════════════════════════════════════════════
# DOCTOR WEBSITE BUILDER & PUBLIC TEMPLATES
# ══════════════════════════════════════════════════════════════════════════════

import re as _re

DOCTOR_SITE_TEMPLATES = [
    {
        'id': 'classic_clinical',
        'name': 'Classic Clinical',
        'description': 'Clean, calm, and reassuring practice layout with structured credentials, service cards, and office hours.',
        'best_for': 'Family medicine, pediatrics, cardiology & multi-specialty clinics',
        'file': 'doctor_sites/classic_clinical.html',
        'default_accent': '#0f766e',
        'palette': ['#0f766e', '#1d4ed8', '#334155', '#f8fafc'],
    },
    {
        'id': 'modern_editorial',
        'name': 'Modern Editorial',
        'description': 'Warm boutique aesthetic with refined serif typography, split portrait hero, and numbered care offerings.',
        'best_for': 'Dermatology, aesthetics, psychiatry & concierge practices',
        'file': 'doctor_sites/modern_editorial.html',
        'default_accent': '#9a5b32',
        'palette': ['#9a5b32', '#1c1917', '#78716c', '#faf7f2'],
    },
    {
        'id': 'executive_dark',
        'name': 'Executive Dark',
        'description': 'High-contrast obsidian theme with glass surfaces, crisp metrics, and bold specialist positioning.',
        'best_for': 'Surgery, neurology, sports medicine & telehealth specialists',
        'file': 'doctor_sites/executive_dark.html',
        'default_accent': '#6366f1',
        'palette': ['#6366f1', '#06b6d4', '#0f172a', '#020617'],
    },
]

_DOCTOR_SITE_TEMPLATE_MAP = {t['id']: t for t in DOCTOR_SITE_TEMPLATES}

_ACCENT_PRESETS = [
    {'name': 'Clinical Teal', 'hex': '#0f766e'},
    {'name': 'Trust Blue', 'hex': '#1d4ed8'},
    {'name': 'Care Indigo', 'hex': '#4f46e5'},
    {'name': 'Warm Terracotta', 'hex': '#9a5b32'},
    {'name': 'Botanical Sage', 'hex': '#15803d'},
    {'name': 'Royal Plum', 'hex': '#7e22ce'},
]


def _slugify_site(raw, fallback_id=None):
    text_val = (raw or '').strip().lower()
    text_val = _re.sub(r'[^a-z0-9]+', '-', text_val).strip('-')
    if not text_val:
        text_val = f'doctor-{fallback_id}' if fallback_id else f'doctor-{uuid.uuid4().hex[:6]}'
    return text_val[:80]


def _safe_url(value):
    val = (value or '').strip()
    if not val:
        return None
    if val.startswith(('https://', 'http://')) or (val.startswith('/') and not val.startswith('//')):
        return val[:500]
    return None


def _safe_hex(value, default='#0f766e'):
    val = (value or '').strip()
    if _re.match(r'^#[0-9a-fA-F]{6}$', val):
        return val.lower()
    return default


def _parse_int_or_none(value, min_val=0, max_val=80):
    raw = (value or '').strip()
    if not raw:
        return None
    try:
        num = int(raw)
    except ValueError:
        return None
    if num < min_val or num > max_val:
        return None
    return num


def _form_truthy(form, name):
    return str(form.get(name) or '').strip().lower() in ('on', 'true', '1', 'yes')


def _doctor_website_compliance(site):
    """Return the publish-readiness checks shown in the website studio."""
    testimonials_text = (site.testimonials or '').strip()
    checks = [
        {
            'id': 'identity',
            'label': 'Practice identity',
            'detail': 'Full name and primary specialty are complete.',
            'ok': bool((site.full_name or '').strip() and (site.specialty or '').strip()),
            'tab': 'tab-identity',
        },
        {
            'id': 'registration',
            'label': 'Medical registration',
            'detail': 'Registration / licence number and medical council are listed.',
            'ok': bool((site.registration_number or '').strip() and (site.medical_council or '').strip()),
            'tab': 'tab-trust',
        },
        {
            'id': 'contact',
            'label': 'Public contact route',
            'detail': 'A clinic phone number or public email is available.',
            'ok': bool((site.phone or '').strip() or (site.email or '').strip()),
            'tab': 'tab-contact',
        },
        {
            'id': 'testimonials',
            'label': 'Patient testimonials handled safely',
            'detail': (
                'Written consent is confirmed for shared patient feedback.'
                if testimonials_text else 'No unconsented patient testimonials are published.'
            ),
            'ok': (not testimonials_text) or bool(site.testimonial_consent),
            'tab': 'tab-about',
        },
        {
            'id': 'attestation',
            'label': 'Accuracy & advertising attestation',
            'detail': 'You confirm your details are accurate and compliant.',
            'ok': bool(site.compliance_attested),
            'tab': 'tab-trust',
        },
    ]
    done = sum(1 for c in checks if c['ok'])
    total = len(checks)
    return {
        'checks': checks,
        'done': done,
        'total': total,
        'percent': int(round((done / total) * 100)) if total else 0,
        'ready': done == total,
        'missing': [c['label'] for c in checks if not c['ok']],
    }


def _populate_website_from_form(site, form, fallback_user=None):
    """Apply sanitized form values onto a DoctorWebsite instance (without committing)."""
    template_name = (form.get('template_name') or '').strip()
    if template_name not in _DOCTOR_SITE_TEMPLATE_MAP:
        template_name = 'classic_clinical'

    default_accent = _DOCTOR_SITE_TEMPLATE_MAP[template_name]['default_accent']
    full_name = (form.get('full_name') or (fallback_user.name if fallback_user else '') or '').strip()[:120]
    specialty = (form.get('specialty') or '').strip()[:120]

    site.template_name      = template_name
    site.accent_color       = _safe_hex(form.get('accent_color'), default=default_accent)
    site.is_published       = _form_truthy(form, 'is_published')
    site.full_name          = full_name or 'Dr. Your Name'
    site.credentials        = (form.get('credentials') or '').strip()[:120] or None
    site.specialty          = specialty or 'General Medicine'
    site.clinic_name        = (form.get('clinic_name') or '').strip()[:160] or None
    site.tagline            = (form.get('tagline') or '').strip()[:220] or None
    site.photo_url          = _safe_url(form.get('photo_url'))
    site.experience_years   = _parse_int_or_none(form.get('experience_years'))
    site.languages          = (form.get('languages') or '').strip()[:220] or None
    site.bio                = (form.get('bio') or '').strip() or None
    site.education          = (form.get('education') or '').strip() or None
    site.certifications     = (form.get('certifications') or '').strip() or None
    site.services           = (form.get('services') or '').strip() or None
    site.conditions_treated = (form.get('conditions_treated') or '').strip() or None
    site.insurance_accepted = (form.get('insurance_accepted') or '').strip() or None
    site.phone              = (form.get('phone') or '').strip()[:60] or None
    site.email              = (form.get('email') or '').strip()[:120] or None
    site.address            = (form.get('address') or '').strip()[:250] or None
    site.city               = (form.get('city') or '').strip()[:120] or None
    site.clinic_hours       = (form.get('clinic_hours') or '').strip() or None
    site.consultation_fee   = (form.get('consultation_fee') or '').strip()[:60] or None
    site.booking_url        = _safe_url(form.get('booking_url'))
    site.social_linkedin    = _safe_url(form.get('social_linkedin'))
    site.social_twitter     = _safe_url(form.get('social_twitter'))

    # Compliance & professional registration
    site.registration_number = (form.get('registration_number') or '').strip()[:80] or None
    site.medical_council     = (form.get('medical_council') or '').strip()[:160] or None
    site.privacy_policy_url  = _safe_url(form.get('privacy_policy_url'))
    site.terms_url           = _safe_url(form.get('terms_url'))

    # Patient testimonials are only retained/rendered when written consent is confirmed.
    site.testimonial_consent = _form_truthy(form, 'testimonial_consent')
    site.testimonials = (
        (form.get('testimonials') or '').strip() or None
        if site.testimonial_consent else None
    )

    attested = _form_truthy(form, 'compliance_attested')
    if attested and not site.compliance_attested:
        site.compliance_attested_at = datetime.datetime.utcnow()
    elif not attested:
        site.compliance_attested_at = None
    site.compliance_attested = attested
    return site


def _build_demo_site(template_id):
    tpl = _DOCTOR_SITE_TEMPLATE_MAP.get(template_id, DOCTOR_SITE_TEMPLATES[0])
    demo = DoctorWebsite(
        slug='dr-maya-patel',
        template_name=tpl['id'],
        accent_color=tpl['default_accent'],
        is_published=True,
        full_name='Dr. Maya Patel',
        credentials='MD, FACC',
        specialty='Interventional Cardiology',
        clinic_name='Harborview Heart & Wellness',
        tagline='Evidence-based cardiovascular care built around listening first and treating the whole person.',
        experience_years=14,
        languages='English, Hindi, Gujarati',
        bio=(
            'Dr. Maya Patel is a board-certified cardiologist dedicated to preventive heart health, '
            'complex lipid management, and minimally invasive diagnostics. She combines modern imaging '
            'with unhurried consultations so every patient leaves with a clear, practical care plan.'
        ),
        education=(
            'MD, Johns Hopkins University School of Medicine\n'
            'Residency in Internal Medicine, Massachusetts General Hospital\n'
            'Fellowship in Cardiology, Cleveland Clinic'
        ),
        certifications=(
            'American Board of Internal Medicine — Cardiovascular Disease\n'
            'Fellow, American College of Cardiology (FACC)\n'
            'Board Certified in Adult Comprehensive Echocardiography'
        ),
        services=(
            'Preventive Heart Screening: Comprehensive risk assessment, ECG, and personalized lifestyle roadmap.\n'
            'Cholesterol & Hypertension Care: Targeted plans for blood pressure control and lipid optimization.\n'
            'Diagnostic Echocardiography: Non-invasive cardiac ultrasound with same-week physician review.\n'
            'Telehealth Follow-Ups: Convenient video visits for medication review and lab interpretation.'
        ),
        conditions_treated='Hypertension, Coronary Artery Disease, Arrhythmia, Heart Failure, High Cholesterol, Chest Pain Evaluation',
        insurance_accepted='BlueCross BlueShield, Aetna, Cigna, UnitedHealthcare, Medicare',
        phone='(415) 555-0194',
        email='care@harborviewheart.example',
        address='420 Bay Street, Suite 300',
        city='San Francisco, CA',
        clinic_hours=(
            'Mon – Thu: 8:30 AM – 5:00 PM\n'
            'Friday: 8:30 AM – 2:30 PM\n'
            'Sat – Sun: Closed'
        ),
        consultation_fee='$220',
        booking_url='#contact',
        testimonials=(
            'Dr. Patel took the time to explain every single result in plain language. I finally feel confident about my health plan. | Robert M.\n'
            'The calmest, most thorough medical visit I have ever experienced. Booking and follow-up were effortless. | Elena S.'
        ),
        registration_number='DEMO-REG-0000',
        medical_council='Sample State Medical Council (demo)',
        testimonial_consent=True,
        compliance_attested=True,
        compliance_attested_at=datetime.datetime.utcnow(),
    )
    return demo, tpl


@app.route('/doctor/website', methods=['GET', 'POST'])
@roles_required(ROLE_DOCTOR)
def doctor_website_builder():
    site = DoctorWebsite.query.filter_by(doctor_id=g.user.id).first()
    profile = DoctorProfile.query.filter_by(user_id=g.user.id).first()

    if request.method == 'POST':
        full_name = (request.form.get('full_name') or '').strip()
        specialty = (request.form.get('specialty') or '').strip()
        if not full_name or not specialty:
            flash('Please provide both your full name and specialty to generate your website.', 'warning')
            return redirect(url_for('doctor_website_builder'))

        raw_slug = request.form.get('slug') or full_name
        slug = _slugify_site(raw_slug, fallback_id=g.user.id)

        conflict = DoctorWebsite.query.filter(
            DoctorWebsite.slug == slug,
            DoctorWebsite.doctor_id != g.user.id
        ).first()
        if conflict:
            flash(f'The URL "/dr/{slug}" is already taken. Please choose a different page link.', 'danger')
            return redirect(url_for('doctor_website_builder'))

        if not site:
            site = DoctorWebsite(doctor_id=g.user.id, slug=slug, full_name=full_name, specialty=specialty)
            db.session.add(site)
        else:
            site.slug = slug

        _populate_website_from_form(site, request.form, fallback_user=g.user)

        if (request.form.get('testimonials') or '').strip() and not site.testimonial_consent:
            flash(
                'Patient testimonials were not saved because written patient consent was not confirmed.',
                'warning',
            )

        # Inform user softly if they pasted an invalid URL scheme
        for field_name, label in [
            ('photo_url', 'Photo URL'),
            ('booking_url', 'Booking URL'),
            ('social_linkedin', 'LinkedIn URL'),
            ('social_twitter', 'X / Twitter URL'),
            ('privacy_policy_url', 'Privacy policy URL'),
            ('terms_url', 'Terms of use URL'),
        ]:
            raw_val = (request.form.get(field_name) or '').strip()
            if raw_val and not _safe_url(raw_val):
                flash(f'{label} was ignored because it must start with http://, https://, or /.', 'warning')

        # Publishing requires all compliance checks (registration, contact, attestation).
        compliance = _doctor_website_compliance(site)
        if site.is_published and not compliance['ready']:
            site.is_published = False
            flash(
                'Saved as a private draft. Complete these checks before publishing: '
                + ', '.join(compliance['missing']) + '.',
                'warning',
            )

        db.session.commit()
        log_action('DoctorWebsite.save', f'Saved website /dr/{site.slug} [{site.template_name}]')
        status_msg = 'published' if site.is_published else 'saved as a private draft'
        flash(f'Your website has been {status_msg} at /dr/{site.slug}!', 'success')
        return redirect(url_for('doctor_website_builder'))

    # GET: prefill defaults for a first-time doctor without saving anything yet
    if not site:
        default_name = g.user.name or ''
        if default_name and not default_name.lower().startswith('dr'):
            default_name = f'Dr. {default_name}'
        site = DoctorWebsite(
            doctor_id=g.user.id,
            slug=_slugify_site(default_name or g.user.name, fallback_id=g.user.id),
            template_name='classic_clinical',
            accent_color='#0f766e',
            is_published=False,
            full_name=default_name,
            specialty=(profile.specialty if profile else ''),
            clinic_name=(g.user.organization or ''),
            email=g.user.email,
        )
        is_saved = False
    else:
        is_saved = True

    public_url = url_for('doctor_public_site', slug=site.slug, _external=True) if is_saved else ''
    return render_template(
        'doctor_website_builder.html',
        user=g.user,
        site=site,
        is_saved=is_saved,
        templates=DOCTOR_SITE_TEMPLATES,
        accent_presets=_ACCENT_PRESETS,
        compliance=_doctor_website_compliance(site),
        public_url=public_url,
    )


@app.route('/doctor/website/preview', methods=['POST'])
@roles_required(ROLE_DOCTOR)
@limiter.limit("60 per minute")
def doctor_website_preview():
    """Render an unsaved live preview from the builder form."""
    temp_site = DoctorWebsite(doctor_id=g.user.id, slug=_slugify_site(request.form.get('slug') or g.user.name, g.user.id))
    _populate_website_from_form(temp_site, request.form, fallback_user=g.user)
    tpl = _DOCTOR_SITE_TEMPLATE_MAP.get(temp_site.template_name, DOCTOR_SITE_TEMPLATES[0])
    return render_template(
        tpl['file'],
        site=temp_site.to_template_data(),
        template_meta=tpl,
        is_preview=True,
        preview_label='Unsaved live preview',
        back_url=url_for('doctor_website_builder'),
    )


@app.route('/doctor/website/templates/<template_id>/demo')
def doctor_website_template_demo(template_id):
    """Preview any website template with sample physician data."""
    if template_id not in _DOCTOR_SITE_TEMPLATE_MAP:
        return 'Template not found', 404
    demo, tpl = _build_demo_site(template_id)
    return render_template(
        tpl['file'],
        site=demo.to_template_data(),
        template_meta=tpl,
        is_preview=True,
        preview_label=f'{tpl["name"]} — sample template preview',
        back_url=url_for('doctor_website_builder') if (g.user and g.user.role == ROLE_DOCTOR) else url_for('landing'),
    )


@app.route('/dr/<slug>')
def doctor_public_site(slug):
    """Publicly rendered website for a doctor."""
    site = DoctorWebsite.query.filter_by(slug=slug.lower()).first()
    if not site:
        return render_template('feature_stub.html', title='Doctor Website Not Found'), 404

    is_owner = bool(g.user and g.user.id == site.doctor_id)
    settings = ClinicSettings.query.first()
    if settings and not settings.seo_pages_enabled and not is_owner:
        return render_template('feature_stub.html', title='SEO Pages Disabled by Clinic'), 404
    if not site.is_published and not is_owner:
        return render_template('feature_stub.html', title='Website Not Yet Published'), 404

    template_override = request.args.get('template') if is_owner else None
    chosen_id = template_override if template_override in _DOCTOR_SITE_TEMPLATE_MAP else site.template_name
    tpl = _DOCTOR_SITE_TEMPLATE_MAP.get(chosen_id, DOCTOR_SITE_TEMPLATES[0])

    data = site.to_template_data()
    if template_override and template_override in _DOCTOR_SITE_TEMPLATE_MAP:
        data['template_name'] = chosen_id

    is_preview = is_owner and (request.args.get('preview') == '1' or not site.is_published or bool(template_override))
    preview_label = 'Draft preview — only visible to you' if not site.is_published else 'Owner preview'
    if template_override and template_override in _DOCTOR_SITE_TEMPLATE_MAP:
        preview_label = f'Previewing {tpl["name"]} template'

    return render_template(
        tpl['file'],
        site=data,
        template_meta=tpl,
        is_preview=is_preview,
        preview_label=preview_label,
        back_url=url_for('doctor_website_builder'),
    )


# ────────────────────────────────────────────────────────────────────────────────
# INTEGRATED CLINICAL SUITE
#   1. Practice Analytics & De-identified Exports  (/analytics)
#   2. Pharmacy Inventory, Shortbook & GST Billing (/pharmacy/inventory)
#   3. Clinical Scribe & Structured Note Templates (/scribe)
#   4. Clinic Settings, Rx Edit Window, CSV Upload & Invites (/clinic/settings)
#   5. IPD Admission, Vitals Log & Discharge       (/ipd)
# ────────────────────────────────────────────────────────────────────────────────

DEFAULT_NOTE_TEMPLATES = [
    {
        'name': 'Default SOAP Note',
        'specialty': 'General',
        'sections': ['Chief Complaints', 'History of Present Illness', 'Vitals & Examination', 'Assessment / Diagnosis', 'Medications & Plan', 'Follow-Up Advice'],
    },
    {
        'name': 'Prescription Summary',
        'specialty': 'General',
        'sections': ['Symptoms', 'Allergies', 'Diagnosis', 'Prescribed Medications', 'Investigations Ordered', 'Dietary & Lifestyle Advice'],
    },
    {
        'name': 'Follow-Up Consultation',
        'specialty': 'General',
        'sections': ['Interval History', 'Medication Adherence', 'Updated Vitals', 'Review of Lab Reports', 'Plan Adjustments'],
    },
    {
        'name': 'Discharge Summary',
        'specialty': 'IPD',
        'sections': ['Admission Diagnosis', 'Hospital Course', 'Procedures Performed', 'Discharge Vitals', 'Discharge Medications', 'Warning Signs & Follow-Up'],
    },
]


def _get_or_create_clinic_settings():
    settings = ClinicSettings.query.first()
    if not settings:
        settings = ClinicSettings(clinic_name='CareConnect Clinic', rx_edit_window_hours=12, consultation_fee=500.0)
        db.session.add(settings)
        db.session.commit()
    return settings


def _seed_default_note_templates():
    if NoteTemplate.query.filter_by(is_default=True).count() == 0:
        for tpl in DEFAULT_NOTE_TEMPLATES:
            db.session.add(NoteTemplate(
                name=tpl['name'],
                specialty=tpl['specialty'],
                sections=tpl['sections'],
                is_default=True,
            ))
        db.session.commit()


def _parse_date_safe(val):
    if not val:
        return None
    for fmt in ('%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y'):
        try:
            return datetime.datetime.strptime(str(val).strip(), fmt).date()
        except ValueError:
            continue
    return None


# ── 1. Practice Analytics & De-identified Data Exports ──────────────────────────
@app.route('/analytics')
@roles_required(ROLE_DOCTOR, ROLE_ADMIN, ROLE_PHARMACY)
def analytics_dashboard():
    return render_template('analytics.html')


@app.route('/api/analytics/summary')
@roles_required(ROLE_DOCTOR, ROLE_ADMIN, ROLE_PHARMACY)
def api_analytics_summary():
    range_key = (request.args.get('range') or '30d').lower()
    now = datetime.datetime.utcnow()
    since = None
    if range_key == '7d':
        since = now - datetime.timedelta(days=7)
    elif range_key == '30d':
        since = now - datetime.timedelta(days=30)
    elif range_key == '90d':
        since = now - datetime.timedelta(days=90)

    rx_q = Prescription.query
    lab_q = LabOrder.query
    appt_q = Appointment.query
    prom_q = PromResponse.query
    inv_q = PharmacyInvoice.query
    ipd_q = IpdAdmission.query
    note_q = ClinicalNote.query

    if g.user.role == ROLE_DOCTOR:
        rx_q = rx_q.filter_by(doctor_id=g.user.id)
        lab_q = lab_q.filter_by(doctor_id=g.user.id)
        appt_q = appt_q.filter_by(provider_id=g.user.id)
        note_q = note_q.filter_by(doctor_id=g.user.id)

    if since:
        rx_q = rx_q.filter(Prescription.created_at >= since)
        lab_q = lab_q.filter(LabOrder.ordered_at >= since)
        appt_q = appt_q.filter(Appointment.appointment_date >= since)
        prom_q = prom_q.filter(PromResponse.submitted_at >= since)
        inv_q = inv_q.filter(PharmacyInvoice.created_at >= since)
        ipd_q = ipd_q.filter(IpdAdmission.admitted_at >= since)
        note_q = note_q.filter(ClinicalNote.created_at >= since)

    rxs = rx_q.all()
    labs = lab_q.all()
    appts = appt_q.all()
    proms = prom_q.all()
    invoices = inv_q.all()
    admissions = ipd_q.all()
    notes_count = note_q.count()

    top_drugs = [{'name': k, 'count': v} for k, v in _Counter_app(
        (r.medication or '').strip() for r in rxs if r.medication
    ).most_common(8)]
    rx_statuses = dict(_Counter_app(r.status for r in rxs))

    top_tests = [{'name': k, 'count': v} for k, v in _Counter_app(
        (l.test or '').strip() for l in labs if l.test
    ).most_common(8)]
    lab_statuses = dict(_Counter_app(l.status for l in labs))
    lab_priorities = dict(_Counter_app(l.priority for l in labs))

    appt_statuses = dict(_Counter_app(a.status for a in appts))
    appt_types = dict(_Counter_app(a.appt_type for a in appts))

    # Daily Rx trend (last 14 buckets or range)
    day_counts = _Counter_app(r.created_at.strftime('%Y-%m-%d') for r in rxs if r.created_at)
    rx_trend = [{'date': d, 'count': day_counts[d]} for d in sorted(day_counts.keys())[-14:]]

    prom_scores = [p.total_score for p in proms if p.total_score is not None]
    avg_prom = round(sum(prom_scores) / len(prom_scores), 1) if prom_scores else 0.0

    pharmacy_revenue = round(sum(float(i.grand_total or 0) for i in invoices), 2)
    ipd_revenue = round(sum(float(a.total_bill or 0) for a in admissions), 2)
    payment_modes = dict(_Counter_app(i.payment_mode for i in invoices))

    active_ipd = IpdAdmission.query.filter_by(status='Admitted').count()
    low_stock_items = PharmacyInventory.query.filter(
        PharmacyInventory.quantity <= PharmacyInventory.reorder_level
    ).count()
    total_patients = User.query.filter_by(role=ROLE_PATIENT).count()
    unique_rx_patients = len({(r.patient_email or r.patient_name or '').lower() for r in rxs if (r.patient_email or r.patient_name)})

    return jsonify({
        'range': range_key,
        'kpis': {
            'total_patients': total_patients,
            'unique_rx_patients': unique_rx_patients,
            'prescriptions': len(rxs),
            'appointments': len(appts),
            'lab_orders': len(labs),
            'scribe_notes': notes_count,
            'active_ipd': active_ipd,
            'ipd_admissions': len(admissions),
            'pharmacy_revenue': pharmacy_revenue,
            'ipd_revenue': ipd_revenue,
            'invoice_count': len(invoices),
            'low_stock_items': low_stock_items,
            'avg_prom_score': avg_prom,
            'prom_submissions': len(proms),
        },
        'top_drugs': top_drugs,
        'rx_statuses': rx_statuses,
        'rx_trend': rx_trend,
        'top_tests': top_tests,
        'lab_statuses': lab_statuses,
        'lab_priorities': lab_priorities,
        'appt_statuses': appt_statuses,
        'appt_types': appt_types,
        'payment_modes': payment_modes,
    })


@app.route('/api/analytics/export')
@roles_required(ROLE_DOCTOR, ROLE_ADMIN, ROLE_PHARMACY)
def api_analytics_export():
    """Export de-identified CSV datasets (no patient names, emails, or phones)."""
    export_type = (request.args.get('type') or 'prescriptions').lower()
    buf = _io_app.StringIO()
    writer = _csv_app.writer(buf)

    if export_type == 'appointments':
        writer.writerow(['record_id', 'date', 'type', 'status', 'provider_id'])
        q = Appointment.query
        if g.user.role == ROLE_DOCTOR:
            q = q.filter_by(provider_id=g.user.id)
        for a in q.order_by(Appointment.appointment_date.desc()).limit(5000).all():
            writer.writerow([f'APT-{a.id}', a.appointment_date.strftime('%Y-%m-%d'), a.appt_type, a.status, f'DR-{a.provider_id}'])
        filename = 'deidentified_appointments.csv'
    elif export_type == 'labs':
        writer.writerow(['order_ref', 'ordered_at', 'test', 'priority', 'status'])
        q = LabOrder.query
        if g.user.role == ROLE_DOCTOR:
            q = q.filter_by(doctor_id=g.user.id)
        for l in q.order_by(LabOrder.ordered_at.desc()).limit(5000).all():
            writer.writerow([l.order_ref, l.ordered_at.strftime('%Y-%m-%d'), l.test, l.priority, l.status])
        filename = 'deidentified_lab_orders.csv'
    else:
        writer.writerow(['record_id', 'date', 'medication', 'dosage', 'duration', 'status'])
        q = Prescription.query
        if g.user.role == ROLE_DOCTOR:
            q = q.filter_by(doctor_id=g.user.id)
        for r in q.order_by(Prescription.created_at.desc()).limit(5000).all():
            writer.writerow([f'RX-{r.id}', r.created_at.strftime('%Y-%m-%d'), r.medication, r.dosage or '', r.duration or '', r.status])
        filename = 'deidentified_prescriptions.csv'

    log_action('Analytics.export', f'Exported de-identified {export_type} CSV')
    return _Response_app(
        buf.getvalue(),
        mimetype='text/csv',
        headers={'Content-Disposition': f'attachment; filename={filename}'},
    )


# ── 2. Pharmacy Inventory, Shortbook & GST Billing (CareConnect Pharmacy ERP) ───
def _resolve_pharmacy_patient(patient_id=None, patient_phone=None, patient_name=None):
    """Resolve a registered Patient user for a pharmacy invoice or OPD Rx."""
    patient = None
    if patient_id:
        try:
            pid = int(patient_id)
        except (TypeError, ValueError):
            pid = None
        if pid:
            candidate = db.session.get(User, pid)
            if candidate and candidate.role == ROLE_PATIENT:
                patient = candidate
    if not patient and patient_phone:
        patient = (
            User.query
            .filter_by(role=ROLE_PATIENT, phone=str(patient_phone).strip())
            .order_by(User.id.asc())
            .first()
        )
    if not patient and patient_name:
        patient = (
            User.query
            .filter(func.lower(User.name) == str(patient_name).strip().lower(), User.role == ROLE_PATIENT)
            .order_by(User.id.asc())
            .first()
        )
    return patient


def _resolve_prescription_patient(rx):
    patient = None
    if rx.patient_id:
        candidate = db.session.get(User, rx.patient_id)
        if candidate and candidate.role == ROLE_PATIENT:
            patient = candidate
    if not patient and rx.patient_email:
        patient = (
            User.query
            .filter(func.lower(User.email) == rx.patient_email.strip().lower(), User.role == ROLE_PATIENT)
            .first()
        )
    if not patient and rx.patient_name:
        patient = _resolve_pharmacy_patient(patient_name=rx.patient_name)
    return patient


def _pharmacy_invoice_payload(inv):
    payload = inv.to_dict()
    patient = None
    if inv.patient_id:
        candidate = db.session.get(User, inv.patient_id)
        if candidate and candidate.role == ROLE_PATIENT:
            patient = candidate
    if not patient:
        patient = _resolve_pharmacy_patient(
            patient_phone=inv.patient_phone,
            patient_name=inv.patient_name,
        )
    if patient:
        payload['patient_id'] = patient.id
        payload['patient_email'] = patient.email or ''
        payload['patient_dashboard_url'] = url_for('patient_dashboard', patient_id=patient.id)
    else:
        payload['patient_email'] = ''
        payload['patient_dashboard_url'] = None
    payload['payment_info_url'] = url_for('api_pharmacy_invoice_payment', invoice_id=inv.id)
    payload['qr_svg_url'] = url_for('api_pharmacy_invoice_qr', invoice_id=inv.id)
    return payload


def _pharmacy_payment_details(inv):
    settings = _get_or_create_clinic_settings()
    configured_upi = (settings.upi_id or '').strip()
    upi_id = configured_upi or 'careconnect@upi'
    clinic_name = (settings.clinic_name or 'CareConnect Pharmacy').strip() or 'CareConnect Pharmacy'
    amount = round(float(inv.grand_total or 0), 2)
    params = _urlencode_app({
        'pa': upi_id,
        'pn': clinic_name,
        'am': f'{amount:.2f}',
        'cu': 'INR',
        'tn': inv.invoice_no,
    })
    return {
        'invoice_id': inv.id,
        'invoice_no': inv.invoice_no,
        'amount': amount,
        'upi_id': upi_id,
        'clinic_name': clinic_name,
        'upi_configured': bool(configured_upi),
        'upi_uri': f'upi://pay?{params}',
        'qr_svg_url': url_for('api_pharmacy_invoice_qr', invoice_id=inv.id),
    }


@app.route('/api/pharmacy/patients', methods=['GET'])
@roles_required(ROLE_PHARMACY, ROLE_DOCTOR, ROLE_ADMIN)
def api_pharmacy_patients():
    q = (request.args.get('q') or '').strip().lower()
    patients = User.query.filter_by(role=ROLE_PATIENT).order_by(User.name.asc()).all()
    rows = []
    for p in patients:
        haystack = f'{p.name or ""} {p.email or ""} {p.phone or ""}'.lower()
        if q and q not in haystack:
            continue
        rows.append({
            'id': p.id,
            'name': p.name,
            'email': p.email or '',
            'phone': p.phone or '',
            'dashboard_url': url_for('patient_dashboard', patient_id=p.id),
        })
    return jsonify({'patients': rows})


@app.route('/api/pharmacy/invoices/<int:invoice_id>/payment', methods=['GET'])
@roles_required(ROLE_PHARMACY, ROLE_DOCTOR, ROLE_ADMIN)
def api_pharmacy_invoice_payment(invoice_id):
    inv = db.session.get(PharmacyInvoice, invoice_id)
    if not inv:
        return jsonify({'error': 'Invoice not found'}), 404
    return jsonify(_pharmacy_payment_details(inv))


@app.route('/api/pharmacy/invoices/<int:invoice_id>/qr.svg', methods=['GET'])
@roles_required(ROLE_PHARMACY, ROLE_DOCTOR, ROLE_ADMIN)
def api_pharmacy_invoice_qr(invoice_id):
    inv = db.session.get(PharmacyInvoice, invoice_id)
    if not inv:
        return jsonify({'error': 'Invoice not found'}), 404
    try:
        import qrcode
        import qrcode.image.svg as qr_svg
    except Exception:
        return jsonify({'error': 'QR generator is not installed on the server'}), 503
    payment = _pharmacy_payment_details(inv)
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=2,
        image_factory=qr_svg.SvgPathImage,
    )
    qr.add_data(payment['upi_uri'])
    qr.make(fit=True)
    img = qr.make_image(fill_color='#0f172a', back_color='#ffffff')
    buf = _io_app.BytesIO()
    img.save(buf)
    return _Response_app(buf.getvalue(), mimetype='image/svg+xml', headers={'Cache-Control': 'no-store'})


@app.route('/billing')
@app.route('/pharmacy')
@app.route('/pharmacy/erp')
@app.route('/pharmacy/billing')
@app.route('/pharmacy/inventory')
@roles_required(ROLE_PHARMACY, ROLE_DOCTOR, ROLE_ADMIN)
def pharmacy_inventory_page():
    initial_tab = (request.args.get('tab') or 'inventory').strip().lower()
    if initial_tab not in ('inventory', 'opd', 'invoices', 'expenses'):
        initial_tab = 'inventory'
    return render_template('pharmacy_inventory.html', initial_tab=initial_tab)


@app.route('/api/pharmacy/inventory', methods=['GET'])
@roles_required(ROLE_PHARMACY, ROLE_DOCTOR, ROLE_ADMIN)
def api_pharmacy_inventory_list():
    q = (request.args.get('q') or '').strip().lower()
    flt = (request.args.get('filter') or 'all').lower()
    items = PharmacyInventory.query.order_by(PharmacyInventory.name.asc()).all()
    dicts = [it.to_dict() for it in items]

    if q:
        dicts = [d for d in dicts if q in d['name'].lower() or q in d['barcode'].lower() or q in d['composition'].lower() or q in d['batch_no'].lower()]
    if flt == 'low_stock':
        dicts = [d for d in dicts if d['low_stock']]
    elif flt == 'expiring':
        dicts = [d for d in dicts if d['expiring_soon'] or d['expired']]

    pending_rx = []
    for rx in Prescription.query.filter_by(status='Pending').order_by(Prescription.created_at.desc()).limit(25).all():
        item = rx.to_dict()
        patient = _resolve_prescription_patient(rx)
        item['patient_id'] = patient.id if patient else None
        item['patient_phone'] = (patient.phone or '') if patient else ''
        item['patient_dashboard_url'] = (
            url_for('patient_dashboard', patient_id=patient.id) if patient else None
        )
        pending_rx.append(item)
    all_dicts = [it.to_dict() for it in items]
    return jsonify({
        'items': dicts,
        'pending_rx': pending_rx,
        'summary': {
            'total_skus': len(all_dicts),
            'total_units': sum(d['quantity'] for d in all_dicts),
            'low_stock_count': sum(1 for d in all_dicts if d['low_stock']),
            'expiring_count': sum(1 for d in all_dicts if d['expiring_soon'] or d['expired']),
            'inventory_value': round(sum(d['quantity'] * d['purchase_price'] for d in all_dicts), 2),
        },
    })


@app.route('/api/pharmacy/inventory', methods=['POST'])
@roles_required(ROLE_PHARMACY, ROLE_DOCTOR, ROLE_ADMIN)
def api_pharmacy_inventory_create():
    data = request.get_json(silent=True) or {}
    name = (data.get('name') or '').strip()
    if not name:
        return jsonify({'error': 'Medicine name is required'}), 400

    try:
        qty = max(0, int(data.get('quantity', 0)))
        reorder = max(0, int(data.get('reorder_level', 15)))
        purchase_price = max(0.0, float(data.get('purchase_price', 0) or 0))
        mrp = max(0.0, float(data.get('mrp', 0) or 0))
        gst_pct = max(0.0, min(28.0, float(data.get('gst_pct', 12) or 0)))
    except (TypeError, ValueError):
        return jsonify({'error': 'Invalid numeric field'}), 400

    med_id = data.get('medicine_id')
    if med_id:
        try:
            med_id = int(med_id)
            if not db.session.get(Medicine, med_id):
                med_id = None
        except (TypeError, ValueError):
            med_id = None

    item = PharmacyInventory(
        owner_id=g.user.id,
        medicine_id=med_id,
        name=name[:255],
        composition=(data.get('composition') or '').strip()[:320],
        manufacturer=(data.get('manufacturer') or '').strip()[:200],
        barcode=(data.get('barcode') or '').strip()[:80],
        batch_no=(data.get('batch_no') or '').strip()[:60],
        expiry_date=_parse_date_safe(data.get('expiry_date')),
        quantity=qty,
        reorder_level=reorder,
        purchase_price=purchase_price,
        mrp=mrp,
        gst_pct=gst_pct,
        supplier=(data.get('supplier') or '').strip()[:160],
    )
    db.session.add(item)
    db.session.commit()
    log_action('PharmacyInventory.create', f'{item.name} qty={item.quantity}')
    return jsonify(item.to_dict()), 201


@app.route('/api/pharmacy/inventory/<int:item_id>', methods=['PATCH'])
@roles_required(ROLE_PHARMACY, ROLE_DOCTOR, ROLE_ADMIN)
def api_pharmacy_inventory_update(item_id):
    item = db.session.get(PharmacyInventory, item_id)
    if not item:
        return jsonify({'error': 'Not found'}), 404
    data = request.get_json(silent=True) or {}
    try:
        if 'quantity' in data:
            item.quantity = max(0, int(data['quantity']))
        if 'reorder_level' in data:
            item.reorder_level = max(0, int(data['reorder_level']))
        if 'mrp' in data:
            item.mrp = max(0.0, float(data['mrp']))
        if 'purchase_price' in data:
            item.purchase_price = max(0.0, float(data['purchase_price']))
        if 'gst_pct' in data:
            item.gst_pct = max(0.0, min(28.0, float(data['gst_pct'])))
        if 'batch_no' in data:
            item.batch_no = str(data['batch_no']).strip()[:60]
        if 'expiry_date' in data:
            item.expiry_date = _parse_date_safe(data['expiry_date'])
    except (TypeError, ValueError):
        return jsonify({'error': 'Invalid numeric value'}), 400
    db.session.commit()
    return jsonify(item.to_dict())


@app.route('/api/pharmacy/inventory/<int:item_id>', methods=['DELETE'])
@roles_required(ROLE_PHARMACY, ROLE_DOCTOR, ROLE_ADMIN)
def api_pharmacy_inventory_delete(item_id):
    item = db.session.get(PharmacyInventory, item_id)
    if not item:
        return jsonify({'error': 'Not found'}), 404
    db.session.delete(item)
    db.session.commit()
    return jsonify({'deleted': item_id})


@app.route('/api/pharmacy/invoices', methods=['GET'])
@roles_required(ROLE_PHARMACY, ROLE_DOCTOR, ROLE_ADMIN)
def api_pharmacy_invoices_list():
    invoices = PharmacyInvoice.query.order_by(PharmacyInvoice.created_at.desc()).limit(50).all()
    return jsonify({'invoices': [_pharmacy_invoice_payload(inv) for inv in invoices]})


@app.route('/api/pharmacy/invoices', methods=['POST'])
@roles_required(ROLE_PHARMACY, ROLE_DOCTOR, ROLE_ADMIN)
def api_pharmacy_invoices_create():
    data = request.get_json(silent=True) or {}
    raw_items = data.get('items') or []
    patient = _resolve_pharmacy_patient(
        patient_id=data.get('patient_id'),
        patient_phone=data.get('patient_phone'),
        patient_name=data.get('patient_name'),
    )
    patient_name = (data.get('patient_name') or '').strip()
    if patient:
        patient_name = patient.name
    if not patient_name or not raw_items:
        return jsonify({'error': 'Patient name and at least one bill item are required'}), 400

    line_items = []
    subtotal = 0.0
    gst_total = 0.0

    for entry in raw_items:
        inv_id = entry.get('inventory_id')
        try:
            qty = int(entry.get('qty', 1))
        except (TypeError, ValueError):
            return jsonify({'error': 'Invalid item quantity'}), 400
        if qty <= 0:
            continue

        try:
            inv_id_int = int(inv_id) if inv_id else None
        except (TypeError, ValueError):
            return jsonify({'error': 'Invalid inventory item'}), 400
        stock_item = db.session.get(PharmacyInventory, inv_id_int) if inv_id_int else None
        if not stock_item:
            return jsonify({'error': f'Inventory item #{inv_id} not found'}), 404
        if stock_item.quantity < qty:
            return jsonify({'error': f'Insufficient stock for {stock_item.name} (available: {stock_item.quantity})'}), 400

        stock_item.quantity -= qty
        line_base = float(stock_item.mrp or 0) * qty
        gst_amt = line_base * (float(stock_item.gst_pct or 0) / 100.0)
        subtotal += line_base
        gst_total += gst_amt
        line_items.append({
            'inventory_id': stock_item.id,
            'name': stock_item.name,
            'batch_no': stock_item.batch_no or '',
            'qty': qty,
            'mrp': round(float(stock_item.mrp or 0), 2),
            'gst_pct': round(float(stock_item.gst_pct or 0), 2),
            'line_total': round(line_base + gst_amt, 2),
        })

    if not line_items:
        return jsonify({'error': 'No valid line items'}), 400

    payment_mode = (data.get('payment_mode') or 'UPI').strip()[:30]
    if payment_mode not in ('UPI', 'Cash', 'Card', 'Credit'):
        payment_mode = 'UPI'

    invoice = PharmacyInvoice(
        invoice_no=f'INV-{uuid.uuid4().hex[:8].upper()}',
        created_by_id=g.user.id,
        patient_id=patient.id if patient else None,
        patient_name=patient_name[:120],
        patient_phone=((patient.phone if patient else '') or data.get('patient_phone') or '').strip()[:30],
        payment_mode=payment_mode,
        items=line_items,
        subtotal=round(subtotal, 2),
        gst_total=round(gst_total, 2),
        grand_total=round(subtotal + gst_total, 2),
    )
    db.session.add(invoice)
    db.session.commit()
    log_action('PharmacyInvoice.create', f'{invoice.invoice_no} total=₹{invoice.grand_total:.2f} patient={invoice.patient_id or "walk-in"}')
    return jsonify(_pharmacy_invoice_payload(invoice)), 201


@app.route('/api/pharmacy/expenses', methods=['GET', 'POST'])
@roles_required(ROLE_PHARMACY, ROLE_DOCTOR, ROLE_ADMIN)
def api_pharmacy_expenses():
    if request.method == 'GET':
        rows = PharmacyExpense.query.order_by(PharmacyExpense.expense_date.desc(), PharmacyExpense.id.desc()).limit(100).all()
        return jsonify({'expenses': [r.to_dict() for r in rows]})

    data = request.get_json(silent=True) or {}
    title = (data.get('title') or '').strip()
    if not title:
        return jsonify({'error': 'Expense title is required'}), 400
    try:
        amount = max(0.0, float(data.get('amount', 0) or 0))
    except (TypeError, ValueError):
        return jsonify({'error': 'Invalid amount'}), 400

    exp_date = _parse_date_safe(data.get('expense_date')) or datetime.date.today()
    exp = PharmacyExpense(
        created_by_id=g.user.id,
        title=title[:160],
        category=(data.get('category') or 'Other').strip()[:60],
        amount=round(amount, 2),
        expense_date=exp_date,
        notes=(data.get('notes') or '').strip()[:255],
    )
    db.session.add(exp)
    db.session.commit()
    log_action('PharmacyExpense.create', f'{exp.title} ₹{exp.amount:.2f}')
    return jsonify(exp.to_dict()), 201


@app.route('/api/pharmacy/expenses/<int:exp_id>', methods=['DELETE'])
@roles_required(ROLE_PHARMACY, ROLE_DOCTOR, ROLE_ADMIN)
def api_pharmacy_expense_delete(exp_id):
    exp = db.session.get(PharmacyExpense, exp_id)
    if not exp:
        return jsonify({'error': 'Not found'}), 404
    db.session.delete(exp)
    db.session.commit()
    return jsonify({'deleted': exp_id})


@app.route('/api/pharmacy/gst-report', methods=['GET'])
@roles_required(ROLE_PHARMACY, ROLE_DOCTOR, ROLE_ADMIN)
def api_pharmacy_gst_report():
    invoices = PharmacyInvoice.query.all()
    expenses = PharmacyExpense.query.all()
    total_sales = round(sum(float(i.grand_total or 0) for i in invoices), 2)
    subtotal = round(sum(float(i.subtotal or 0) for i in invoices), 2)
    gst_collected = round(sum(float(i.gst_total or 0) for i in invoices), 2)
    total_expenses = round(sum(float(e.amount or 0) for e in expenses), 2)
    net_profit = round(subtotal - total_expenses, 2)
    by_category = {}
    for e in expenses:
        by_category[e.category] = round(by_category.get(e.category, 0.0) + float(e.amount or 0), 2)
    return jsonify({
        'invoice_count': len(invoices),
        'subtotal': subtotal,
        'gst_collected': gst_collected,
        'total_sales': total_sales,
        'total_expenses': total_expenses,
        'net_profit': net_profit,
        'expenses_by_category': by_category,
    })


# ── 3. Clinical Scribe & Structured Note Templates ──────────────────────────────
@app.route('/scribe')
@roles_required(ROLE_DOCTOR, ROLE_ADMIN)
def clinical_scribe_page():
    _seed_default_note_templates()
    patients = User.query.filter_by(role=ROLE_PATIENT).order_by(User.name.asc()).all()
    return render_template('clinical_scribe.html', patients=patients)


@app.route('/api/scribe/templates', methods=['GET'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN)
def api_scribe_templates_list():
    _seed_default_note_templates()
    tpls = NoteTemplate.query.order_by(NoteTemplate.is_default.desc(), NoteTemplate.name.asc()).all()
    return jsonify({'templates': [t.to_dict() for t in tpls]})


@app.route('/api/scribe/templates', methods=['POST'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN)
def api_scribe_templates_create():
    data = request.get_json(silent=True) or {}
    name = (data.get('name') or '').strip()
    raw_sections = data.get('sections') or []
    if isinstance(raw_sections, str):
        sections = [s.strip() for s in raw_sections.splitlines() if s.strip()]
    else:
        sections = [str(s).strip() for s in raw_sections if str(s).strip()]

    if not name or not sections:
        return jsonify({'error': 'Template name and at least one section are required'}), 400

    tpl = NoteTemplate(
        owner_id=g.user.id,
        name=name[:120],
        specialty=(data.get('specialty') or 'General').strip()[:100],
        sections=sections[:20],
        is_default=False,
    )
    db.session.add(tpl)
    db.session.commit()
    return jsonify(tpl.to_dict()), 201


@app.route('/api/scribe/notes', methods=['GET'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN)
def api_scribe_notes_list():
    q = ClinicalNote.query
    if g.user.role == ROLE_DOCTOR:
        q = q.filter_by(doctor_id=g.user.id)
    notes = q.order_by(ClinicalNote.created_at.desc()).limit(30).all()
    return jsonify({'notes': [n.to_dict() for n in notes]})


@app.route('/api/scribe/notes', methods=['POST'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN)
def api_scribe_notes_create():
    data = request.get_json(silent=True) or {}
    patient_name = (data.get('patient_name') or '').strip()
    if not patient_name:
        return jsonify({'error': 'Patient name is required'}), 400

    structured = data.get('structured_note')
    if not isinstance(structured, dict):
        structured = {}

    tpl_id = data.get('template_id')
    if tpl_id:
        try:
            tpl_id = int(tpl_id)
            if not db.session.get(NoteTemplate, tpl_id):
                tpl_id = None
        except (TypeError, ValueError):
            tpl_id = None

    note = ClinicalNote(
        doctor_id=g.user.id,
        template_id=tpl_id,
        patient_name=patient_name[:120],
        patient_email=(data.get('patient_email') or '').strip()[:120],
        language=(data.get('language') or 'en-IN').strip()[:40],
        transcript=data.get('transcript') or '',
        session_context=data.get('session_context') or '',
        structured_note={str(k)[:100]: str(v) for k, v in structured.items()},
    )
    db.session.add(note)
    db.session.commit()
    log_action('ClinicalNote.create', f'Note #{note.id} for {note.patient_name}')
    return jsonify(note.to_dict()), 201


@app.route('/api/scribe/notes/<int:note_id>', methods=['DELETE'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN)
def api_scribe_notes_delete(note_id):
    note = db.session.get(ClinicalNote, note_id)
    if not note:
        return jsonify({'error': 'Not found'}), 404
    if g.user.role == ROLE_DOCTOR and note.doctor_id != g.user.id:
        return jsonify({'error': 'Forbidden'}), 403
    db.session.delete(note)
    db.session.commit()
    return jsonify({'deleted': note_id})


@app.route('/api/scribe/push-rx', methods=['POST'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN)
def api_scribe_push_rx():
    """Create OPD Prescription records directly from CareConnect Scribe structured medications."""
    data = request.get_json(silent=True) or {}
    patient_name = (data.get('patient_name') or '').strip()
    meds = data.get('medications') or []
    if not patient_name or not meds:
        return jsonify({'error': 'Patient name and at least one medication are required'}), 400

    created_ids = []
    for item in meds[:15]:
        med_name = (item.get('medication') if isinstance(item, dict) else str(item)).strip()
        if not med_name:
            continue
        rx = Prescription(
            doctor_id=g.user.id,
            patient_name=patient_name[:120],
            patient_email=(data.get('patient_email') or '').strip()[:120],
            medication=med_name[:200],
            dosage=(item.get('dosage') or 'As directed').strip()[:100] if isinstance(item, dict) else 'As directed',
            duration=(item.get('duration') or '5 days').strip()[:80] if isinstance(item, dict) else '5 days',
            notes=(item.get('notes') or 'Generated via CareConnect Scribe').strip()[:300] if isinstance(item, dict) else 'Generated via CareConnect Scribe',
            status='Pending',
        )
        db.session.add(rx)
        db.session.flush()
        created_ids.append(rx.id)

    db.session.commit()
    log_action('CareConnectScribe.push_rx', f'Created {len(created_ids)} Rx for {patient_name}')
    return jsonify({'created_count': len(created_ids), 'prescription_ids': created_ids}), 201


# ── 4. Clinic Management, Rx Edit Window, CSV Upload & Invite Flow ──────────────
@app.route('/clinic/settings')
@roles_required(ROLE_DOCTOR, ROLE_ADMIN)
def clinic_settings_page():
    settings = _get_or_create_clinic_settings()
    invites = ClinicInvite.query.order_by(ClinicInvite.created_at.desc()).all()
    staff = User.query.filter(User.role.in_([ROLE_DOCTOR, ROLE_PATHOLOGY, ROLE_PHARMACY, ROLE_ADMIN])).order_by(User.name.asc()).all()
    return render_template('clinic_settings.html', settings=settings, invites=invites, staff=staff)


@app.route('/api/clinic/settings', methods=['GET', 'POST'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN)
def api_clinic_settings():
    settings = _get_or_create_clinic_settings()
    if request.method == 'GET':
        return jsonify(settings.to_dict())

    data = request.get_json(silent=True) or {}
    if 'clinic_name' in data and str(data['clinic_name']).strip():
        settings.clinic_name = str(data['clinic_name']).strip()[:160]
    if 'address' in data:
        settings.address = str(data['address']).strip()
    if 'pincode' in data:
        settings.pincode = str(data['pincode']).strip()[:20]
    if 'rx_edit_window_hours' in data:
        try:
            hrs = int(data['rx_edit_window_hours'])
            if hrs not in (0, 1, 6, 12, 24, 48, 72, 168):
                hrs = max(0, min(168, hrs))
            settings.rx_edit_window_hours = hrs
        except (TypeError, ValueError):
            return jsonify({'error': 'Invalid Rx edit window'}), 400
    if 'consultation_fee' in data:
        try:
            settings.consultation_fee = max(0.0, float(data['consultation_fee']))
        except (TypeError, ValueError):
            return jsonify({'error': 'Invalid consultation fee'}), 400
    if 'payment_provider' in data:
        settings.payment_provider = str(data['payment_provider']).strip()[:40]
    if 'payment_connected' in data:
        settings.payment_connected = bool(data['payment_connected'])
    if 'upi_id' in data:
        settings.upi_id = str(data['upi_id']).strip()[:120]
    if 'abdm_enabled' in data:
        settings.abdm_enabled = bool(data['abdm_enabled'])
    if 'google_review_url' in data:
        url_val = str(data['google_review_url']).strip()[:300]
        if url_val and not url_val.lower().startswith(('http://', 'https://')):
            return jsonify({'error': 'Google Review URL must start with http:// or https://'}), 400
        settings.google_review_url = url_val
    if 'seo_pages_enabled' in data:
        settings.seo_pages_enabled = bool(data['seo_pages_enabled'])
    if 'require_2fa' in data:
        settings.require_2fa = bool(data['require_2fa'])
    if data.get('rotate_api_token'):
        settings.api_token = f'cc_live_{uuid.uuid4().hex}'

    db.session.commit()
    log_action('ClinicSettings.update', f'rx_window={settings.rx_edit_window_hours}h seo={settings.seo_pages_enabled}')
    return jsonify(settings.to_dict())


@app.route('/api/clinic/patients/sample-csv')
@roles_required(ROLE_DOCTOR, ROLE_ADMIN)
def api_clinic_patients_sample_csv():
    sample = (
        'name,email,age_or_dob,phone\n'
        'Aarav Sharma,aarav.sharma@example.com,1992-04-15,+919876543210\n'
        'Priya Nair,priya.nair@example.com,34,+919812345678\n'
    )
    return _Response_app(
        sample,
        mimetype='text/csv',
        headers={'Content-Disposition': 'attachment; filename=patient_upload_sample.csv'},
    )


@app.route('/api/clinic/patients/upload', methods=['POST'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN)
def api_clinic_patients_upload():
    file = request.files.get('file')
    if not file or not file.filename.lower().endswith('.csv'):
        return jsonify({'error': 'Please upload a .csv file'}), 400

    try:
        raw = file.read(2 * 1024 * 1024).decode('utf-8-sig', errors='replace')
    except Exception:
        return jsonify({'error': 'Unable to read CSV file'}), 400

    reader = _csv_app.DictReader(_io_app.StringIO(raw))
    created = 0
    skipped = 0
    errors = []

    for idx, row in enumerate(reader, start=2):
        norm = {str(k).strip().lower(): (str(v).strip() if v is not None else '') for k, v in row.items() if k}
        name = norm.get('name') or norm.get('full_name') or ''
        email = (norm.get('email') or '').lower()
        age_or_dob = norm.get('age_or_dob') or norm.get('age') or norm.get('dob') or ''
        raw_phone = norm.get('phone') or norm.get('phone_number') or norm.get('mobile') or ''

        if not name or not email or '@' not in email:
            errors.append(f'Row {idx}: missing valid name or email')
            skipped += 1
            continue
        phone, phone_err = _clean_phone(raw_phone)
        if phone_err:
            errors.append(f'Row {idx}: {phone_err}')
            skipped += 1
            continue
        if not age_or_dob:
            errors.append(f'Row {idx}: age or date of birth is required')
            skipped += 1
            continue
        if User.query.filter_by(email=email).first():
            skipped += 1
            continue

        user = User(
            name=name[:100],
            email=email[:120],
            phone=phone,
            role=ROLE_PATIENT,
            onboarding_complete=False,
        )
        db.session.add(user)
        created += 1

    upload_log = PatientUploadLog(
        filename=(file.filename or 'patients.csv')[:200],
        uploaded_by_id=g.user.id,
        success_count=created,
        failed_count=len(errors),
        status='Completed' if not errors else 'Completed with Warnings',
    )
    db.session.add(upload_log)
    db.session.commit()
    log_action('Clinic.patient_upload', f'created={created}, skipped={skipped}')
    return jsonify({'created': created, 'skipped': skipped, 'errors': errors[:20], 'log': upload_log.to_dict()})


@app.route('/api/clinic/patients/uploads', methods=['GET'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN)
def api_clinic_patient_uploads():
    logs = PatientUploadLog.query.order_by(PatientUploadLog.created_at.desc()).limit(25).all()
    return jsonify({'uploads': [l.to_dict() for l in logs]})


@app.route('/api/clinic/seo-pages', methods=['GET'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN)
def api_clinic_seo_pages():
    settings = _get_or_create_clinic_settings()
    sites = DoctorWebsite.query.order_by(DoctorWebsite.updated_at.desc()).all()
    return jsonify({
        'master_enabled': bool(settings.seo_pages_enabled),
        'sites': [
            {
                'id': s.id,
                'doctor_id': s.doctor_id,
                'doctor_name': s.full_name or (s.doctor.name if s.doctor else 'Doctor'),
                'slug': s.slug,
                'is_published': bool(s.is_published),
                'compliance_ready': _doctor_website_compliance(s)['ready'],
                'public_url': url_for('doctor_public_site', slug=s.slug),
            }
            for s in sites
        ],
    })


@app.route('/api/clinic/seo-pages/<int:site_id>/toggle', methods=['POST'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN)
def api_clinic_seo_page_toggle(site_id):
    site = db.session.get(DoctorWebsite, site_id)
    if not site:
        return jsonify({'error': 'Not found'}), 404
    if not site.is_published:
        compliance = _doctor_website_compliance(site)
        if not compliance['ready']:
            return jsonify({
                'error': 'Complete registration details and compliance attestation before publishing: '
                         + ', '.join(compliance['missing'])
            }), 400
    site.is_published = not bool(site.is_published)
    db.session.commit()
    return jsonify({'id': site.id, 'is_published': bool(site.is_published)})


@app.route('/api/clinic/questionnaires', methods=['GET', 'POST'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN)
def api_clinic_questionnaires():
    if request.method == 'GET':
        rows = QuestionnaireAssociation.query.order_by(QuestionnaireAssociation.created_at.desc()).all()
        return jsonify({'questionnaires': [r.to_dict() for r in rows]})

    data = request.get_json(silent=True) or {}
    name = (data.get('name') or '').strip()
    workflow_id = (data.get('workflow_id') or '').strip()
    if not name or not workflow_id:
        return jsonify({'error': 'Name and Workflow ID are required'}), 400
    q = QuestionnaireAssociation(
        name=name[:140],
        workflow_id=workflow_id[:80],
        description=(data.get('description') or '').strip()[:300],
        is_active=True,
    )
    db.session.add(q)
    db.session.commit()
    return jsonify(q.to_dict()), 201


@app.route('/api/clinic/questionnaires/<int:qid>', methods=['PATCH', 'DELETE'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN)
def api_clinic_questionnaire_item(qid):
    q = db.session.get(QuestionnaireAssociation, qid)
    if not q:
        return jsonify({'error': 'Not found'}), 404
    if request.method == 'DELETE':
        db.session.delete(q)
        db.session.commit()
        return jsonify({'deleted': qid})
    data = request.get_json(silent=True) or {}
    if 'is_active' in data:
        q.is_active = bool(data['is_active'])
    db.session.commit()
    return jsonify(q.to_dict())


@app.route('/api/clinic/attributes', methods=['GET', 'POST'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN)
def api_clinic_attributes():
    if request.method == 'GET':
        rows = CustomAttribute.query.order_by(CustomAttribute.scope.asc(), CustomAttribute.label.asc()).all()
        return jsonify({'attributes': [r.to_dict() for r in rows]})

    data = request.get_json(silent=True) or {}
    label = (data.get('label') or '').strip()
    if not label:
        return jsonify({'error': 'Attribute label is required'}), 400
    scope = (data.get('scope') or 'OPD').strip()
    if scope not in ('OPD', 'IPD', 'Patient'):
        scope = 'OPD'
    color = _safe_hex(data.get('color'), '#4f46e5')
    attr = CustomAttribute(scope=scope, label=label[:80], color=color)
    db.session.add(attr)
    db.session.commit()
    return jsonify(attr.to_dict()), 201


@app.route('/api/clinic/attributes/<int:aid>', methods=['DELETE'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN)
def api_clinic_attribute_delete(aid):
    attr = db.session.get(CustomAttribute, aid)
    if not attr:
        return jsonify({'error': 'Not found'}), 404
    db.session.delete(attr)
    db.session.commit()
    return jsonify({'deleted': aid})


@app.route('/api/clinic/invites', methods=['GET', 'POST'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN)
def api_clinic_invites():
    if request.method == 'GET':
        invites = ClinicInvite.query.order_by(ClinicInvite.created_at.desc()).all()
        return jsonify({'invites': [i.to_dict() for i in invites]})

    data = request.get_json(silent=True) or {}
    email = (data.get('email') or '').strip().lower()
    if not email or '@' not in email:
        return jsonify({'error': 'Valid email is required'}), 400
    role = (data.get('role') or ROLE_DOCTOR).strip()
    if role not in (ROLE_DOCTOR, ROLE_PATHOLOGY, ROLE_PHARMACY, ROLE_ADMIN, 'Basic Staff'):
        role = ROLE_DOCTOR
    seat_tier = 'Premium' if role in (ROLE_DOCTOR, ROLE_ADMIN) else 'Basic'

    invite = ClinicInvite(
        email=email[:120],
        name=(data.get('name') or '').strip()[:120],
        role=role,
        seat_tier=seat_tier,
        status='Invited',
        invited_by_id=g.user.id,
    )
    db.session.add(invite)
    db.session.commit()
    log_action('ClinicInvite.create', f'Invited {email} as {role} ({seat_tier})')
    return jsonify(invite.to_dict()), 201


@app.route('/api/clinic/invites/<int:invite_id>', methods=['PATCH'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN)
def api_clinic_invite_update(invite_id):
    invite = db.session.get(ClinicInvite, invite_id)
    if not invite:
        return jsonify({'error': 'Not found'}), 404
    data = request.get_json(silent=True) or {}
    new_status = (data.get('status') or '').strip()
    if new_status in ('Invited', 'Accepted', 'Revoked'):
        invite.status = new_status
        db.session.commit()
    return jsonify(invite.to_dict())


# ── 5. IPD Admission, Vitals & Discharge ────────────────────────────────────────
@app.route('/ipd')
@roles_required(ROLE_DOCTOR, ROLE_ADMIN, ROLE_PHARMACY)
def ipd_dashboard():
    return render_template('ipd_dashboard.html')


@app.route('/api/ipd/admissions', methods=['GET'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN, ROLE_PHARMACY)
def api_ipd_list():
    status = (request.args.get('status') or 'all').strip()
    q = IpdAdmission.query
    if status in ('Admitted', 'Discharged'):
        q = q.filter_by(status=status)
    rows = q.order_by(IpdAdmission.admitted_at.desc()).all()
    all_rows = IpdAdmission.query.all()
    return jsonify({
        'admissions': [r.to_dict() for r in rows],
        'summary': {
            'admitted': sum(1 for r in all_rows if r.status == 'Admitted'),
            'discharged': sum(1 for r in all_rows if r.status == 'Discharged'),
            'total_billing': round(sum(float(r.total_bill or 0) for r in all_rows), 2),
        },
    })


@app.route('/api/ipd/admissions', methods=['POST'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN, ROLE_PHARMACY)
def api_ipd_create():
    data = request.get_json(silent=True) or {}
    patient_name = (data.get('patient_name') or '').strip()
    diagnosis = (data.get('diagnosis') or '').strip()
    if not patient_name or not diagnosis:
        return jsonify({'error': 'Patient name and diagnosis are required'}), 400

    adm = IpdAdmission(
        admission_ref=f'IPD-{uuid.uuid4().hex[:6].upper()}',
        doctor_id=g.user.id,
        patient_name=patient_name[:120],
        patient_email=(data.get('patient_email') or '').strip()[:120],
        ward=(data.get('ward') or 'General Ward').strip()[:60],
        bed_no=(data.get('bed_no') or 'G-01').strip()[:30],
        diagnosis=diagnosis[:255],
        status='Admitted',
        vitals_log=[],
    )
    db.session.add(adm)
    db.session.commit()
    log_action('IPD.admit', f'{adm.admission_ref} {adm.patient_name} ({adm.ward}/{adm.bed_no})')
    return jsonify(adm.to_dict()), 201


@app.route('/api/ipd/admissions/<int:adm_id>/vitals', methods=['POST'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN, ROLE_PHARMACY)
def api_ipd_add_vitals(adm_id):
    adm = db.session.get(IpdAdmission, adm_id)
    if not adm:
        return jsonify({'error': 'Not found'}), 404
    data = request.get_json(silent=True) or {}
    entry = {
        'recorded_at': datetime.datetime.utcnow().strftime('%Y-%m-%d %H:%M'),
        'bp': str(data.get('bp') or '').strip()[:20],
        'hr': str(data.get('hr') or '').strip()[:15],
        'temp': str(data.get('temp') or '').strip()[:15],
        'spo2': str(data.get('spo2') or '').strip()[:15],
        'notes': str(data.get('notes') or '').strip()[:200],
    }
    if not any((entry['bp'], entry['hr'], entry['temp'], entry['spo2'])):
        return jsonify({'error': 'Provide at least one vital reading'}), 400
    log = list(adm.vitals_log or [])
    log.insert(0, entry)
    adm.vitals_log = log[:50]
    db.session.commit()
    return jsonify(adm.to_dict())


@app.route('/api/ipd/admissions/<int:adm_id>/discharge', methods=['POST'])
@roles_required(ROLE_DOCTOR, ROLE_ADMIN, ROLE_PHARMACY)
def api_ipd_discharge(adm_id):
    adm = db.session.get(IpdAdmission, adm_id)
    if not adm:
        return jsonify({'error': 'Not found'}), 404
    data = request.get_json(silent=True) or {}
    adm.status = 'Discharged'
    adm.discharge_summary = (data.get('discharge_summary') or '').strip()
    try:
        adm.total_bill = max(0.0, float(data.get('total_bill', adm.total_bill) or 0))
    except (TypeError, ValueError):
        return jsonify({'error': 'Invalid bill amount'}), 400
    adm.discharged_at = datetime.datetime.utcnow()
    db.session.commit()
    log_action('IPD.discharge', f'{adm.admission_ref} bill=₹{adm.total_bill:.2f}')
    return jsonify(adm.to_dict())


# ────────────────────────────────────────────────────────────────────────────────
# OTTEHR INTEGRATION
# ────────────────────────────────────────────────────────────────────────────────

try:
    from ottehr_routes import ottehr_bp
    from batch_sync import schedule_batch_sync
    
    # Register Ottehr API Blueprint
    app.register_blueprint(ottehr_bp, url_prefix='/api/ottehr')
    app.logger.info("✅ Ottehr API blueprint registered")
    
    # Start batch sync scheduler if enabled
    if app.config.get('OTTEHR_ENABLED'):
        with app.app_context():
            schedule_batch_sync(app, interval_hours=1)
            app.logger.info("✅ Ottehr batch sync scheduler started")
except ImportError as e:
    app.logger.warning(f"⚠️ Ottehr integration skipped: {str(e)}")

# Seed marketplace surgical catalogues after all helpers/routes are defined
with app.app_context():
    _seed_marketplace_consumables()
    _seed_marketplace_instruments()


# ────────────────────────────────────────────────────────────────────────────────
if __name__ == '__main__':
    app.run(host="0.0.0.0", port=5005, debug=True)
