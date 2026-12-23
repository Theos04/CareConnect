from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash
import datetime

db = SQLAlchemy()

# ─────────────────────────────────────────────────────────────────────────────
# USER
# ─────────────────────────────────────────────────────────────────────────────
class User(db.Model):
    __tablename__ = 'user'

    id               = db.Column(db.Integer, primary_key=True)
    email            = db.Column(db.String(120), unique=True, nullable=False, index=True)
    name             = db.Column(db.String(100), nullable=False)
    password_hash    = db.Column(db.String(256), nullable=True)
    google_id        = db.Column(db.String(120), unique=True, nullable=True)
    role             = db.Column(db.String(50),  nullable=False, default='Patient', index=True)
    organization     = db.Column(db.String(120), nullable=True)
    phone            = db.Column(db.String(30),  nullable=True)
    onboarding_complete = db.Column(db.Boolean, nullable=False, default=True)

    # relationships (back-populated by child models)
    prescriptions_as_doctor  = db.relationship(
        'Prescription', foreign_keys='Prescription.doctor_id',
        backref=db.backref('doctor', lazy='joined'), lazy='dynamic'
    )
    prescriptions_as_patient = db.relationship(
        'Prescription', foreign_keys='Prescription.patient_id',
        backref=db.backref('patient', lazy='joined'), lazy='dynamic'
    )
    lab_orders_issued = db.relationship(
        'LabOrder', foreign_keys='LabOrder.doctor_id',
        backref=db.backref('doctor', lazy='joined'), lazy='dynamic'
    )

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        if not self.password_hash:
            return False
        return check_password_hash(self.password_hash, password)

    def __repr__(self):
        return f'<User {self.email} [{self.role}]>'


# ─────────────────────────────────────────────────────────────────────────────
# FACILITY TYPE
# ─────────────────────────────────────────────────────────────────────────────
class FacilityType(db.Model):
    __tablename__ = 'facility_type'

    id   = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), unique=True, nullable=False)


# ─────────────────────────────────────────────────────────────────────────────
# DOCTOR PROFILE
# ─────────────────────────────────────────────────────────────────────────────
class DoctorProfile(db.Model):
    __tablename__ = 'doctor_profile'

    id               = db.Column(db.Integer, primary_key=True)
    user_id          = db.Column(db.Integer, db.ForeignKey('user.id'), unique=True, nullable=False)
    medical_license  = db.Column(db.String(80),  nullable=False)
    specialty        = db.Column(db.String(120), nullable=False)
    council          = db.Column(db.String(120), nullable=True)
    facility_type_id = db.Column(db.Integer, db.ForeignKey('facility_type.id'), nullable=True)

    user          = db.relationship('User', backref=db.backref('doctor_profile', uselist=False))
    facility_type = db.relationship('FacilityType')


# ─────────────────────────────────────────────────────────────────────────────
# PRESCRIPTION
# ─────────────────────────────────────────────────────────────────────────────
class Prescription(db.Model):
    __tablename__ = 'prescription'

    # Composite indexes for the two most common query patterns
    __table_args__ = (
        db.Index('ix_rx_doctor_id',  'doctor_id'),
        db.Index('ix_rx_patient_id', 'patient_id'),
        db.Index('ix_rx_status',     'status'),
        db.Index('ix_rx_created_at', 'created_at'),
    )

    id             = db.Column(db.Integer, primary_key=True)
    doctor_id      = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    patient_id     = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    # Denormalised patient name/email for cases where patient has no account
    patient_name   = db.Column(db.String(120), nullable=False)
    patient_email  = db.Column(db.String(120), nullable=True,  index=True)
    medication     = db.Column(db.String(200), nullable=False)
    dosage         = db.Column(db.String(200), nullable=True)
    duration       = db.Column(db.String(100), nullable=True)
    notes          = db.Column(db.Text,        nullable=True)
    status         = db.Column(
        db.String(20), nullable=False, default='Pending',
        # Pending | Filled | Completed | Cancelled
    )
    created_at     = db.Column(db.DateTime, nullable=False,
                               default=datetime.datetime.utcnow)
    updated_at     = db.Column(db.DateTime, nullable=False,
                               default=datetime.datetime.utcnow,
                               onupdate=datetime.datetime.utcnow)

    def to_dict(self):
        return {
            'id':            self.id,
            'doctor_name':   self.doctor.name  if self.doctor  else '',
            'doctor_email':  self.doctor.email if self.doctor  else '',
            'patient_name':  self.patient_name,
            'patient_email': self.patient_email or '',
            'medication':    self.medication,
            'dosage':        self.dosage   or '',
            'duration':      self.duration or '',
            'notes':         self.notes    or '',
            'status':        self.status,
            'date':          self.created_at.strftime('%Y-%m-%d'),
        }

    def __repr__(self):
        return f'<Prescription #{self.id} {self.medication} [{self.status}]>'


# ─────────────────────────────────────────────────────────────────────────────
# LAB ORDER
# ─────────────────────────────────────────────────────────────────────────────
class LabOrder(db.Model):
    __tablename__ = 'lab_order'

    __table_args__ = (
        db.Index('ix_lab_doctor_id',    'doctor_id'),
        db.Index('ix_lab_patient_name', 'patient_name'),
        db.Index('ix_lab_status',       'status'),
        db.Index('ix_lab_ordered_at',   'ordered_at'),
    )

    id           = db.Column(db.Integer, primary_key=True)
    order_ref    = db.Column(db.String(20), unique=True, nullable=False)  # e.g. LAB-1001
    doctor_id    = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    patient_name = db.Column(db.String(120), nullable=False)
    test         = db.Column(db.String(200), nullable=False)
    priority     = db.Column(db.String(20),  nullable=False, default='Routine')
    status       = db.Column(db.String(40),  nullable=False, default='Sample received')
    notes        = db.Column(db.Text,        nullable=True)
    ordered_at   = db.Column(db.DateTime, nullable=False,
                             default=datetime.datetime.utcnow)
    updated_at   = db.Column(db.DateTime, nullable=False,
                             default=datetime.datetime.utcnow,
                             onupdate=datetime.datetime.utcnow)

    def to_dict(self):
        return {
            'id':           self.order_ref,
            'patient_name': self.patient_name,
            'test':         self.test,
            'priority':     self.priority,
            'status':       self.status,
            'ordered_at':   self.ordered_at.strftime('%Y-%m-%d'),
            'notes':        self.notes or '',
        }

    def __repr__(self):
        return f'<LabOrder {self.order_ref} [{self.status}]>'


# ─────────────────────────────────────────────────────────────────────────────
# AUDIT LOG
# ─────────────────────────────────────────────────────────────────────────────
class AuditLog(db.Model):
    __tablename__ = 'audit_log'

    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    action     = db.Column(db.String(200), nullable=False)
    timestamp  = db.Column(db.DateTime, default=datetime.datetime.utcnow, index=True)
    ip_address = db.Column(db.String(45))
    details    = db.Column(db.Text)

    user = db.relationship('User', backref=db.backref('audit_logs', lazy=True))


# ─────────────────────────────────────────────────────────────────────────────
# CONVERSATION & MESSAGE  (Secure Messaging)
# ─────────────────────────────────────────────────────────────────────────────
class Conversation(db.Model):
    __tablename__ = 'conversation'
    __table_args__ = (
        db.Index('ix_conv_patient_id',  'patient_id'),
        db.Index('ix_conv_provider_id', 'provider_id'),
    )

    id          = db.Column(db.Integer, primary_key=True)
    patient_id  = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    provider_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    created_at  = db.Column(db.DateTime, default=datetime.datetime.utcnow)
    updated_at  = db.Column(db.DateTime, default=datetime.datetime.utcnow,
                            onupdate=datetime.datetime.utcnow)

    patient  = db.relationship('User', foreign_keys=[patient_id],
                               backref=db.backref('conversations_as_patient', lazy='dynamic'))
    provider = db.relationship('User', foreign_keys=[provider_id],
                               backref=db.backref('conversations_as_provider', lazy='dynamic'))
    messages = db.relationship('Message', backref='conversation',
                               lazy='dynamic', order_by='Message.timestamp')

    @property
    def unread_count_for_patient(self):
        return self.messages.filter_by(sender_role='provider', read=False).count()

    def last_message_dict(self):
        msg = self.messages.order_by(Message.timestamp.desc()).first()
        return {
            'text': msg.content[:60] if msg else '',
            'time': msg.timestamp.strftime('%H:%M') if msg else '',
        }


class Message(db.Model):
    __tablename__ = 'message'
    __table_args__ = (
        db.Index('ix_msg_conversation_id', 'conversation_id'),
        db.Index('ix_msg_timestamp',       'timestamp'),
    )

    id              = db.Column(db.Integer, primary_key=True)
    conversation_id = db.Column(db.Integer, db.ForeignKey('conversation.id'), nullable=False)
    sender_id       = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    sender_role     = db.Column(db.String(20), nullable=False)  # 'patient' | 'provider'
    content         = db.Column(db.Text, nullable=False)
    read            = db.Column(db.Boolean, default=False, nullable=False)
    timestamp       = db.Column(db.DateTime, default=datetime.datetime.utcnow, nullable=False)

    sender = db.relationship('User', foreign_keys=[sender_id])

    def to_dict(self):
        return {
            'id':          self.id,
            'sender':      self.sender_role,
            'sender_name': self.sender.name if self.sender else '',
            'content':     self.content,
            'read':        self.read,
            'timestamp':   self.timestamp.isoformat(),
        }


# ─────────────────────────────────────────────────────────────────────────────
# APPOINTMENT
# ─────────────────────────────────────────────────────────────────────────────
class Appointment(db.Model):
    __tablename__ = 'appointment'
    __table_args__ = (
        db.Index('ix_appt_patient_id',  'patient_id'),
        db.Index('ix_appt_provider_id', 'provider_id'),
        db.Index('ix_appt_date',        'appointment_date'),
        db.Index('ix_appt_status',      'status'),
    )

    id               = db.Column(db.Integer, primary_key=True)
    patient_id       = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    provider_id      = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    appointment_date = db.Column(db.DateTime, nullable=False)
    appt_type        = db.Column(db.String(20), nullable=False, default='virtual')
    reason           = db.Column(db.Text, nullable=True)
    status           = db.Column(db.String(20), nullable=False, default='scheduled')
    video_room_id    = db.Column(db.String(100), nullable=True)
    created_at       = db.Column(db.DateTime, default=datetime.datetime.utcnow)

    patient  = db.relationship('User', foreign_keys=[patient_id],
                               backref=db.backref('appointments_as_patient', lazy='dynamic'))
    provider = db.relationship('User', foreign_keys=[provider_id],
                               backref=db.backref('appointments_as_provider', lazy='dynamic'))

    def to_dict(self):
        return {
            'id':               self.id,
            'patient_name':     self.patient.name  if self.patient  else '',
            'provider_name':    self.provider.name if self.provider else '',
            'appointment_date': self.appointment_date.isoformat(),
            'type':             self.appt_type,
            'reason':           self.reason or '',
            'status':           self.status,
            'video_room_id':    self.video_room_id or '',
        }


# ─────────────────────────────────────────────────────────────────────────────
# MEDICATION REMINDER  (Adherence Tracking)
# ─────────────────────────────────────────────────────────────────────────────
class MedicationReminder(db.Model):
    __tablename__ = 'medication_reminder'
    __table_args__ = (
        db.Index('ix_reminder_patient_date', 'patient_id', 'date'),
    )

    id              = db.Column(db.Integer, primary_key=True)
    patient_id      = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    prescription_id = db.Column(db.Integer, db.ForeignKey('prescription.id'), nullable=True)
    medication_name = db.Column(db.String(200), nullable=False)
    dosage          = db.Column(db.String(100), nullable=True)
    scheduled_time  = db.Column(db.Time, nullable=False)
    taken           = db.Column(db.Boolean, default=False, nullable=False)
    taken_at        = db.Column(db.DateTime, nullable=True)
    date            = db.Column(db.Date, nullable=False,
                                default=lambda: datetime.datetime.utcnow().date())

    patient      = db.relationship('User', backref=db.backref('reminders', lazy='dynamic'))
    prescription = db.relationship('Prescription', backref=db.backref('reminders', lazy='dynamic'))

    def to_dict(self):
        return {
            'id':              self.id,
            'medication_name': self.medication_name,
            'dosage':          self.dosage or '',
            'scheduled_time':  self.scheduled_time.strftime('%H:%M'),
            'taken':           self.taken,
            'taken_at':        self.taken_at.isoformat() if self.taken_at else None,
            'date':            self.date.isoformat(),
        }


# ─────────────────────────────────────────────────────────────────────────────
# PROM RESPONSE  (Patient-Reported Outcome Measures)
# ─────────────────────────────────────────────────────────────────────────────
class PromResponse(db.Model):
    __tablename__ = 'prom_response'
    __table_args__ = (
        db.Index('ix_prom_patient_date', 'patient_id', 'submitted_at'),
    )

    id           = db.Column(db.Integer, primary_key=True)
    patient_id   = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    responses    = db.Column(db.JSON, nullable=False)   # {question_id: value, ...}
    total_score  = db.Column(db.Float, nullable=True)
    submitted_at = db.Column(db.DateTime, default=datetime.datetime.utcnow, nullable=False)

    patient = db.relationship('User', backref=db.backref('prom_responses', lazy='dynamic'))

    def to_dict(self):
        return {
            'id':           self.id,
            'responses':    self.responses,
            'total_score':  self.total_score,
            'submitted_at': self.submitted_at.isoformat(),
        }


# ─────────────────────────────────────────────────────────────────────────────
# DOCTOR WEBSITE  (Template-driven public website builder)
# ─────────────────────────────────────────────────────────────────────────────
import re as _re

def _parse_lines(value):
    if not value:
        return []
    return [line.strip() for line in str(value).splitlines() if line.strip()]

def _parse_csv(value):
    if not value:
        return []
    return [item.strip() for item in str(value).split(',') if item.strip()]


class DoctorWebsite(db.Model):
    __tablename__ = 'doctor_website'

    id               = db.Column(db.Integer, primary_key=True)
    doctor_id        = db.Column(db.Integer, db.ForeignKey('user.id'), unique=True, nullable=False)
    slug             = db.Column(db.String(100), unique=True, nullable=False, index=True)
    template_name    = db.Column(db.String(40),  nullable=False, default='classic_clinical')
    accent_color     = db.Column(db.String(20),  nullable=False, default='#0f766e')
    is_published     = db.Column(db.Boolean,     nullable=False, default=True)

    # Identity & Hero
    full_name        = db.Column(db.String(120), nullable=False)
    credentials      = db.Column(db.String(120), nullable=True)
    specialty        = db.Column(db.String(120), nullable=False)
    clinic_name      = db.Column(db.String(160), nullable=True)
    tagline          = db.Column(db.String(220), nullable=True)
    photo_url        = db.Column(db.String(500), nullable=True)
    experience_years = db.Column(db.Integer,     nullable=True)
    languages        = db.Column(db.String(220), nullable=True)

    # About & Practice
    bio                = db.Column(db.Text, nullable=True)
    education          = db.Column(db.Text, nullable=True)
    certifications     = db.Column(db.Text, nullable=True)
    services           = db.Column(db.Text, nullable=True)
    conditions_treated = db.Column(db.Text, nullable=True)
    insurance_accepted = db.Column(db.Text, nullable=True)

    # Contact, Location & Hours
    phone            = db.Column(db.String(60),  nullable=True)
    email            = db.Column(db.String(120), nullable=True)
    address          = db.Column(db.String(250), nullable=True)
    city             = db.Column(db.String(120), nullable=True)
    clinic_hours     = db.Column(db.Text,        nullable=True)
    consultation_fee = db.Column(db.String(60),  nullable=True)
    booking_url      = db.Column(db.String(500), nullable=True)
    social_linkedin  = db.Column(db.String(300), nullable=True)
    social_twitter   = db.Column(db.String(300), nullable=True)

    # Patient Testimonials (only displayed with documented consent)
    testimonials     = db.Column(db.Text, nullable=True)

    # Professional registration, legal links & compliance attestation
    registration_number    = db.Column(db.String(80),  nullable=True)
    medical_council        = db.Column(db.String(160), nullable=True)
    privacy_policy_url     = db.Column(db.String(500), nullable=True)
    terms_url              = db.Column(db.String(500), nullable=True)
    testimonial_consent    = db.Column(db.Boolean, nullable=False, default=False, server_default='0')
    compliance_attested    = db.Column(db.Boolean, nullable=False, default=False, server_default='0')
    compliance_attested_at = db.Column(db.DateTime, nullable=True)

    created_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow,
                           onupdate=datetime.datetime.utcnow)

    doctor = db.relationship('User', backref=db.backref('website', uselist=False))

    @property
    def initials(self):
        cleaned = _re.sub(r'^\s*dr\.?\s+', '', self.full_name or '', flags=_re.IGNORECASE).strip()
        parts = [p for p in cleaned.split() if p]
        if not parts:
            return 'DR'
        if len(parts) == 1:
            return parts[0][:2].upper()
        return (parts[0][0] + parts[-1][0]).upper()

    @property
    def accent_rgb(self):
        color = (self.accent_color or '#0f766e').strip()
        if _re.match(r'^#[0-9a-fA-F]{6}$', color):
            return f"{int(color[1:3], 16)}, {int(color[3:5], 16)}, {int(color[5:7], 16)}"
        return '15, 118, 110'

    def parse_services(self):
        items = []
        for line in _parse_lines(self.services):
            if '|' in line:
                title, desc = line.split('|', 1)
            elif ':' in line:
                title, desc = line.split(':', 1)
            else:
                title, desc = line, ''
            title = title.strip()
            if title:
                items.append({'title': title, 'description': desc.strip()})
        return items

    def parse_hours(self):
        items = []
        for line in _parse_lines(self.clinic_hours):
            if '|' in line:
                day, hours = line.split('|', 1)
            else:
                parts = _re.split(r':\s+', line, maxsplit=1)
                day, hours = (parts[0], parts[1]) if len(parts) == 2 else (line, '')
            items.append({'day': day.strip(), 'hours': hours.strip()})
        return items

    def parse_testimonials(self):
        # Patient testimonials are only rendered when written consent is confirmed.
        if not self.testimonial_consent:
            return []
        items = []
        for line in _parse_lines(self.testimonials):
            if '|' in line:
                quote, author = line.rsplit('|', 1)
                items.append({'quote': quote.strip().strip('"\''), 'author': author.strip() or 'Verified Patient'})
            else:
                items.append({'quote': line.strip().strip('"\''), 'author': 'Verified Patient'})
        return items

    def to_template_data(self):
        return {
            'slug':               self.slug or '',
            'template_name':      self.template_name or 'classic_clinical',
            'accent_color':       self.accent_color or '#0f766e',
            'accent_rgb':         self.accent_rgb,
            'is_published':       bool(self.is_published),
            'full_name':          self.full_name or 'Dr. Your Name',
            'initials':           self.initials,
            'credentials':        self.credentials or '',
            'specialty':          self.specialty or 'Medical Specialist',
            'clinic_name':        self.clinic_name or '',
            'tagline':            self.tagline or '',
            'photo_url':          self.photo_url or '',
            'experience_years':   self.experience_years,
            'languages':          _parse_csv(self.languages),
            'bio':                self.bio or '',
            'education':          _parse_lines(self.education),
            'certifications':     _parse_lines(self.certifications),
            'services':           self.parse_services(),
            'conditions_treated': _parse_csv(self.conditions_treated),
            'insurance_accepted': _parse_csv(self.insurance_accepted),
            'phone':              self.phone or '',
            'email':              self.email or '',
            'address':            self.address or '',
            'city':               self.city or '',
            'clinic_hours':       self.parse_hours(),
            'consultation_fee':   self.consultation_fee or '',
            'booking_url':        self.booking_url or '',
            'social_linkedin':    self.social_linkedin or '',
            'social_twitter':     self.social_twitter or '',
            'registration_number': self.registration_number or '',
            'medical_council':    self.medical_council or '',
            'privacy_policy_url': self.privacy_policy_url or '',
            'terms_url':          self.terms_url or '',
            'testimonial_consent': bool(self.testimonial_consent),
            'compliance_attested': bool(self.compliance_attested),
            'updated_display':    self.updated_at.strftime('%d %B %Y') if self.updated_at else '',
            'testimonials':       self.parse_testimonials(),
        }

    def __repr__(self):
        return f'<DoctorWebsite /dr/{self.slug} [{self.template_name}]>'


# ─────────────────────────────────────────────────────────────────────────────
# MEDICINE  (Indian Medicine Dataset catalogue — 250k+ SKUs)
# ─────────────────────────────────────────────────────────────────────────────
class Medicine(db.Model):
    __tablename__ = 'medicine'

    __table_args__ = (
        db.Index('ix_med_name', 'name'),
        db.Index('ix_med_composition', 'composition'),
        db.Index('ix_med_manufacturer', 'manufacturer_name'),
        db.Index('ix_med_category_active', 'category', 'is_discontinued'),
        db.Index('ix_med_dosage_form', 'dosage_form'),
        db.Index('ix_med_price', 'price'),
    )

    id                  = db.Column(db.Integer, primary_key=True)
    name                = db.Column(db.String(255), nullable=False)
    price               = db.Column(db.Float, nullable=True)
    is_discontinued     = db.Column(db.Boolean, nullable=False, default=False)
    manufacturer_name   = db.Column(db.String(255), nullable=True)
    medicine_type       = db.Column(db.String(60), nullable=True)
    pack_size_label     = db.Column(db.String(150), nullable=True)
    short_composition1  = db.Column(db.String(255), nullable=True)
    short_composition2  = db.Column(db.String(255), nullable=True)
    composition         = db.Column(db.String(520), nullable=True)
    dosage_form         = db.Column(db.String(60), nullable=True)
    strength            = db.Column(db.String(120), nullable=True)
    category            = db.Column(db.String(80), nullable=True)
    prescription_required = db.Column(db.Boolean, nullable=False, default=True)
    specification       = db.Column(db.Text, nullable=True)

    def to_marketplace_dict(self):
        pack = (self.pack_size_label or '').strip()
        comp = (self.composition or '').strip()
        mfr  = (self.manufacturer_name or '').strip()
        spec = (self.specification or '').strip()
        med_type = (self.medicine_type or 'allopathy').lower()
        is_consumable = med_type == 'consumable' or (
            self.category or '').strip().lower() in ('surgical consumables', 'surgical')
        is_instrument = med_type == 'instrument'
        if is_instrument or is_consumable:
            has_price = self.price is not None and float(self.price) > 0
            return {
                'id':                    f'IND-{self.id}',
                'db_id':                 self.id,
                'name':                  self.name,
                'generic_name':          (self.short_composition1 or '').strip() or (
                    'Surgical instrument' if is_instrument else 'Surgical consumable'
                ),
                'manufacturer':          mfr or 'Multi-brand supplier',
                'category':              self.category or 'Surgical',
                'dosage_form':           self.dosage_form or (
                    'Surgical Instrument' if is_instrument else 'Consumable'
                ),
                'strength':              self.strength or '',
                'pack_size_label':       pack or ('Unit' if is_instrument else 'Each'),
                'price':                 round(float(self.price), 2) if has_price else 0.0,
                'price_on_request':      not has_price,
                'stock':                 0 if self.is_discontinued else 100,
                'prescription_required': bool(self.prescription_required),
                'is_discontinued':       bool(self.is_discontinued),
                'medicine_type':         med_type,
                'product_type':          'instrument' if is_instrument else 'consumable',
                'catalogue_ref':         self.short_composition2 or '',
                'specification':         spec,
                'description':           spec or (
                    'Surgical instrument — specification available on request.'
                    if is_instrument else 'Specification available on request.'
                ),
            }
        desc_parts = []
        if pack:
            desc_parts.append(pack.capitalize())
        if comp:
            desc_parts.append(f'Contains {comp}')
        elif mfr:
            desc_parts.append(f'Manufactured by {mfr}')
        if self.is_discontinued:
            desc_parts.append('Currently discontinued')
        return {
            'id':                    f'IND-{self.id}',
            'db_id':                 self.id,
            'name':                  self.name,
            'generic_name':          comp or 'Standard Formulation',
            'manufacturer':          mfr or 'Verified Manufacturer',
            'category':              self.category or 'General Medicine',
            'dosage_form':           self.dosage_form or 'Unit',
            'strength':              self.strength or '',
            'pack_size_label':       pack,
            'price':                 round(float(self.price), 2) if self.price is not None else 0.0,
            'price_on_request':      False,
            'stock':                 0 if self.is_discontinued else 100,
            'prescription_required': bool(self.prescription_required),
            'is_discontinued':       bool(self.is_discontinued),
            'medicine_type':         self.medicine_type or 'allopathy',
            'description':           ' • '.join(desc_parts) if desc_parts else 'Authentic pharmaceutical product',
        }

    def to_pharma_dict(self):
        return {
            'id':                    self.id,
            'drug_name':             self.name.lower(),
            'name':                  self.name,
            'brand_names':           [self.name],
            'composition':           self.composition or '',
            'short_composition1':    self.short_composition1 or '',
            'short_composition2':    self.short_composition2 or '',
            'manufacturer':          self.manufacturer_name or '',
            'price':                 round(float(self.price), 2) if self.price is not None else None,
            'pack_size_label':       self.pack_size_label or '',
            'dosage_form':           self.dosage_form or '',
            'strength':              self.strength or '',
            'category':              self.category or 'General Medicine',
            'medicine_type':         self.medicine_type or 'allopathy',
            'prescription_required': bool(self.prescription_required),
            'is_discontinued':       bool(self.is_discontinued),
            'source':                'indian_medicine_dataset',
        }

    def __repr__(self):
        return f'<Medicine #{self.id} {self.name}>'


# ─────────────────────────────────────────────────────────────────────────────
# PHARMACY INVENTORY & BILLING  (CareConnect OPD-synced pharmacy ERP)
# ─────────────────────────────────────────────────────────────────────────────
class PharmacyInventory(db.Model):
    __tablename__ = 'pharmacy_inventory'
    __table_args__ = (
        db.Index('ix_phinv_medicine_id', 'medicine_id'),
        db.Index('ix_phinv_barcode', 'barcode'),
        db.Index('ix_phinv_expiry', 'expiry_date'),
    )

    id             = db.Column(db.Integer, primary_key=True)
    owner_id       = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    medicine_id    = db.Column(db.Integer, db.ForeignKey('medicine.id'), nullable=True)
    name           = db.Column(db.String(255), nullable=False)
    composition    = db.Column(db.String(320), nullable=True)
    manufacturer   = db.Column(db.String(200), nullable=True)
    barcode        = db.Column(db.String(80), nullable=True)
    batch_no       = db.Column(db.String(60), nullable=True)
    expiry_date    = db.Column(db.Date, nullable=True)
    quantity       = db.Column(db.Integer, nullable=False, default=0)
    reorder_level  = db.Column(db.Integer, nullable=False, default=15)
    purchase_price = db.Column(db.Float, nullable=False, default=0.0)
    mrp            = db.Column(db.Float, nullable=False, default=0.0)
    gst_pct        = db.Column(db.Float, nullable=False, default=12.0)
    supplier       = db.Column(db.String(160), nullable=True)
    updated_at     = db.Column(db.DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)

    medicine = db.relationship('Medicine')

    def to_dict(self):
        today = datetime.date.today()
        expiring_soon = bool(self.expiry_date and self.expiry_date <= today + datetime.timedelta(days=30))
        expired = bool(self.expiry_date and self.expiry_date < today)
        return {
            'id':             self.id,
            'medicine_id':    self.medicine_id,
            'name':           self.name,
            'composition':    self.composition or '',
            'manufacturer':   self.manufacturer or '',
            'barcode':        self.barcode or '',
            'batch_no':       self.batch_no or '',
            'expiry_date':    self.expiry_date.isoformat() if self.expiry_date else '',
            'quantity':       self.quantity,
            'reorder_level':  self.reorder_level,
            'low_stock':      self.quantity <= self.reorder_level,
            'expiring_soon':  expiring_soon,
            'expired':        expired,
            'purchase_price': round(float(self.purchase_price or 0), 2),
            'mrp':            round(float(self.mrp or 0), 2),
            'gst_pct':        round(float(self.gst_pct or 0), 2),
            'supplier':       self.supplier or '',
        }


class PharmacyInvoice(db.Model):
    __tablename__ = 'pharmacy_invoice'
    __table_args__ = (
        db.Index('ix_phinv_inv_created', 'created_at'),
    )

    id            = db.Column(db.Integer, primary_key=True)
    invoice_no    = db.Column(db.String(32), unique=True, nullable=False)
    created_by_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    patient_id    = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True, index=True)
    patient_name  = db.Column(db.String(120), nullable=False)
    patient_phone = db.Column(db.String(30), nullable=True)
    payment_mode  = db.Column(db.String(30), nullable=False, default='UPI')
    items         = db.Column(db.JSON, nullable=False, default=list)
    subtotal      = db.Column(db.Float, nullable=False, default=0.0)
    gst_total     = db.Column(db.Float, nullable=False, default=0.0)
    grand_total   = db.Column(db.Float, nullable=False, default=0.0)
    created_at    = db.Column(db.DateTime, default=datetime.datetime.utcnow, nullable=False)

    patient = db.relationship('User', foreign_keys=[patient_id])

    def to_dict(self):
        return {
            'id':            self.id,
            'invoice_no':    self.invoice_no,
            'patient_id':    self.patient_id,
            'patient_name':  self.patient_name,
            'patient_phone': self.patient_phone or '',
            'payment_mode':  self.payment_mode,
            'items':         self.items or [],
            'subtotal':      round(float(self.subtotal or 0), 2),
            'gst_total':     round(float(self.gst_total or 0), 2),
            'grand_total':   round(float(self.grand_total or 0), 2),
            'created_at':    self.created_at.strftime('%Y-%m-%d %H:%M'),
        }


# ─────────────────────────────────────────────────────────────────────────────
# CLINICAL SCRIBE & NOTE TEMPLATES
# ─────────────────────────────────────────────────────────────────────────────
class NoteTemplate(db.Model):
    __tablename__ = 'note_template'

    id         = db.Column(db.Integer, primary_key=True)
    owner_id   = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    name       = db.Column(db.String(120), nullable=False)
    specialty  = db.Column(db.String(100), nullable=True, default='General')
    sections   = db.Column(db.JSON, nullable=False, default=list)  # list of section heading strings
    is_default = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, default=datetime.datetime.utcnow)

    def to_dict(self):
        return {
            'id':         self.id,
            'name':       self.name,
            'specialty':  self.specialty or 'General',
            'sections':   self.sections or [],
            'is_default': bool(self.is_default),
        }


class ClinicalNote(db.Model):
    __tablename__ = 'clinical_note'
    __table_args__ = (
        db.Index('ix_cnote_doctor_created', 'doctor_id', 'created_at'),
    )

    id              = db.Column(db.Integer, primary_key=True)
    doctor_id       = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    template_id     = db.Column(db.Integer, db.ForeignKey('note_template.id'), nullable=True)
    patient_name    = db.Column(db.String(120), nullable=False)
    patient_email   = db.Column(db.String(120), nullable=True)
    language        = db.Column(db.String(40), nullable=False, default='en-IN')
    transcript      = db.Column(db.Text, nullable=True)
    session_context = db.Column(db.Text, nullable=True)
    structured_note = db.Column(db.JSON, nullable=False, default=dict)  # {section: text}
    created_at      = db.Column(db.DateTime, default=datetime.datetime.utcnow, nullable=False)

    doctor   = db.relationship('User', foreign_keys=[doctor_id])
    template = db.relationship('NoteTemplate')

    def to_dict(self):
        return {
            'id':              self.id,
            'template_id':     self.template_id,
            'template_name':   self.template.name if self.template else 'Custom Note',
            'patient_name':    self.patient_name,
            'patient_email':   self.patient_email or '',
            'language':        self.language,
            'transcript':      self.transcript or '',
            'session_context': self.session_context or '',
            'structured_note': self.structured_note or {},
            'created_at':      self.created_at.strftime('%Y-%m-%d %H:%M'),
        }


# ─────────────────────────────────────────────────────────────────────────────
# CLINIC SETTINGS & INVITE FLOW
# ─────────────────────────────────────────────────────────────────────────────
class ClinicSettings(db.Model):
    __tablename__ = 'clinic_settings'

    id                   = db.Column(db.Integer, primary_key=True)
    clinic_name          = db.Column(db.String(160), nullable=False, default='CareConnect Clinic')
    address              = db.Column(db.Text, nullable=True)
    pincode              = db.Column(db.String(20), nullable=True)
    rx_edit_window_hours = db.Column(db.Integer, nullable=False, default=12)
    consultation_fee     = db.Column(db.Float, nullable=False, default=500.0)
    payment_provider     = db.Column(db.String(40), nullable=False, default='None')
    payment_connected    = db.Column(db.Boolean, nullable=False, default=False)
    upi_id               = db.Column(db.String(120), nullable=True)
    abdm_enabled         = db.Column(db.Boolean, nullable=False, default=False)
    google_review_url    = db.Column(db.String(300), nullable=True)
    seo_pages_enabled    = db.Column(db.Boolean, nullable=False, default=True)
    require_2fa          = db.Column(db.Boolean, nullable=False, default=False)
    api_token            = db.Column(db.String(64), nullable=True)
    updated_at           = db.Column(db.DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)

    def to_dict(self):
        return {
            'clinic_name':          self.clinic_name,
            'address':              self.address or '',
            'pincode':              self.pincode or '',
            'rx_edit_window_hours': self.rx_edit_window_hours,
            'consultation_fee':     round(float(self.consultation_fee or 0), 2),
            'payment_provider':     self.payment_provider or 'None',
            'payment_connected':    bool(self.payment_connected),
            'upi_id':               self.upi_id or '',
            'abdm_enabled':         bool(self.abdm_enabled),
            'google_review_url':    self.google_review_url or '',
            'seo_pages_enabled':    bool(self.seo_pages_enabled),
            'require_2fa':          bool(self.require_2fa),
            'api_token':            self.api_token or '',
        }


class ClinicInvite(db.Model):
    __tablename__ = 'clinic_invite'

    id            = db.Column(db.Integer, primary_key=True)
    email         = db.Column(db.String(120), nullable=False, index=True)
    name          = db.Column(db.String(120), nullable=True)
    role          = db.Column(db.String(50), nullable=False, default='Doctor')
    seat_tier     = db.Column(db.String(20), nullable=False, default='Basic')  # Basic | Premium
    status        = db.Column(db.String(20), nullable=False, default='Invited')  # Invited | Accepted | Revoked
    invited_by_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    created_at    = db.Column(db.DateTime, default=datetime.datetime.utcnow, nullable=False)

    invited_by = db.relationship('User', foreign_keys=[invited_by_id])

    def to_dict(self):
        return {
            'id':         self.id,
            'email':      self.email,
            'name':       self.name or '',
            'role':       self.role,
            'seat_tier':  self.seat_tier,
            'status':     self.status,
            'invited_by': self.invited_by.name if self.invited_by else 'Admin',
            'created_at': self.created_at.strftime('%Y-%m-%d %H:%M'),
        }


# ─────────────────────────────────────────────────────────────────────────────
# IPD ADMISSION & DISCHARGE
# ─────────────────────────────────────────────────────────────────────────────
class IpdAdmission(db.Model):
    __tablename__ = 'ipd_admission'
    __table_args__ = (
        db.Index('ix_ipd_status_admitted', 'status', 'admitted_at'),
    )

    id                = db.Column(db.Integer, primary_key=True)
    admission_ref     = db.Column(db.String(24), unique=True, nullable=False)
    doctor_id         = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    patient_name      = db.Column(db.String(120), nullable=False)
    patient_email     = db.Column(db.String(120), nullable=True)
    ward              = db.Column(db.String(60), nullable=False, default='General Ward')
    bed_no            = db.Column(db.String(30), nullable=False, default='G-01')
    diagnosis         = db.Column(db.String(255), nullable=False)
    status            = db.Column(db.String(20), nullable=False, default='Admitted')  # Admitted | Discharged
    vitals_log        = db.Column(db.JSON, nullable=False, default=list)
    discharge_summary = db.Column(db.Text, nullable=True)
    total_bill        = db.Column(db.Float, nullable=False, default=0.0)
    admitted_at       = db.Column(db.DateTime, default=datetime.datetime.utcnow, nullable=False)
    discharged_at     = db.Column(db.DateTime, nullable=True)

    doctor = db.relationship('User', foreign_keys=[doctor_id])

    def to_dict(self):
        return {
            'id':                self.id,
            'admission_ref':     self.admission_ref,
            'doctor_name':       self.doctor.name if self.doctor else '',
            'patient_name':      self.patient_name,
            'patient_email':     self.patient_email or '',
            'ward':              self.ward,
            'bed_no':            self.bed_no,
            'diagnosis':         self.diagnosis,
            'status':            self.status,
            'vitals_log':        self.vitals_log or [],
            'discharge_summary': self.discharge_summary or '',
            'total_bill':        round(float(self.total_bill or 0), 2),
            'admitted_at':       self.admitted_at.strftime('%Y-%m-%d %H:%M'),
            'discharged_at':     self.discharged_at.strftime('%Y-%m-%d %H:%M') if self.discharged_at else '',
        }


# ─────────────────────────────────────────────────────────────────────────────
# PATIENT VITALS  (outpatient / clinic vitals recorded from dashboard)
# ─────────────────────────────────────────────────────────────────────────────
class PatientVital(db.Model):
    __tablename__ = 'patient_vital'
    __table_args__ = (
        db.Index('ix_vital_patient_recorded', 'patient_id', 'recorded_at'),
    )

    id              = db.Column(db.Integer, primary_key=True)
    patient_id      = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    recorded_by     = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    recorded_at     = db.Column(db.DateTime, nullable=False, default=datetime.datetime.utcnow)
    bp              = db.Column(db.String(30), nullable=True)
    hr              = db.Column(db.String(20), nullable=True)
    temp            = db.Column(db.String(20), nullable=True)
    spo2            = db.Column(db.String(20), nullable=True)
    weight          = db.Column(db.String(20), nullable=True)
    height          = db.Column(db.String(20), nullable=True)
    notes           = db.Column(db.Text, nullable=True)

    patient  = db.relationship('User', foreign_keys=[patient_id],
                               backref=db.backref('vitals', lazy='dynamic'))
    recorder = db.relationship('User', foreign_keys=[recorded_by])

    def to_dict(self):
        return {
            'id':              self.id,
            'recorded_at':     self.recorded_at.strftime('%Y-%m-%d %H:%M'),
            'bp':              self.bp or '',
            'hr':              self.hr or '',
            'temp':            self.temp or '',
            'spo2':            self.spo2 or '',
            'weight':          self.weight or '',
            'height':          self.height or '',
            'notes':           self.notes or '',
            'recorded_by':     self.recorder.name if self.recorder else '',
        }


# ─────────────────────────────────────────────────────────────────────────────
# CARECONNECT CLINIC UTILITIES & PHARMACY EXPENSES
# ─────────────────────────────────────────────────────────────────────────────
class QuestionnaireAssociation(db.Model):
    __tablename__ = 'questionnaire_association'

    id          = db.Column(db.Integer, primary_key=True)
    name        = db.Column(db.String(140), nullable=False)
    workflow_id = db.Column(db.String(80), nullable=False)
    description = db.Column(db.String(300), nullable=True)
    is_active   = db.Column(db.Boolean, nullable=False, default=True)
    created_at  = db.Column(db.DateTime, default=datetime.datetime.utcnow, nullable=False)

    def to_dict(self):
        return {
            'id':          self.id,
            'name':        self.name,
            'workflow_id': self.workflow_id,
            'description': self.description or '',
            'is_active':   bool(self.is_active),
            'created_at':  self.created_at.strftime('%Y-%m-%d %H:%M'),
        }


class CustomAttribute(db.Model):
    __tablename__ = 'custom_attribute'

    id         = db.Column(db.Integer, primary_key=True)
    scope      = db.Column(db.String(20), nullable=False, default='OPD')  # OPD | IPD | Patient
    label      = db.Column(db.String(80), nullable=False)
    color      = db.Column(db.String(16), nullable=False, default='#4f46e5')
    created_at = db.Column(db.DateTime, default=datetime.datetime.utcnow, nullable=False)

    def to_dict(self):
        return {
            'id':         self.id,
            'scope':      self.scope,
            'label':      self.label,
            'color':      self.color,
            'created_at': self.created_at.strftime('%Y-%m-%d %H:%M'),
        }


class PatientUploadLog(db.Model):
    __tablename__ = 'patient_upload_log'

    id             = db.Column(db.Integer, primary_key=True)
    filename       = db.Column(db.String(200), nullable=False)
    uploaded_by_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    success_count  = db.Column(db.Integer, nullable=False, default=0)
    failed_count   = db.Column(db.Integer, nullable=False, default=0)
    status         = db.Column(db.String(30), nullable=False, default='Completed')
    created_at     = db.Column(db.DateTime, default=datetime.datetime.utcnow, nullable=False)

    uploaded_by = db.relationship('User', foreign_keys=[uploaded_by_id])

    def to_dict(self):
        return {
            'id':            self.id,
            'filename':      self.filename,
            'uploaded_by':   self.uploaded_by.name if self.uploaded_by else 'Admin',
            'success_count': self.success_count,
            'failed_count':  self.failed_count,
            'status':        self.status,
            'created_at':    self.created_at.strftime('%Y-%m-%d %H:%M'),
        }


class PharmacyExpense(db.Model):
    __tablename__ = 'pharmacy_expense'

    id            = db.Column(db.Integer, primary_key=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    title         = db.Column(db.String(160), nullable=False)
    category      = db.Column(db.String(60), nullable=False, default='Other')
    amount        = db.Column(db.Float, nullable=False, default=0.0)
    expense_date  = db.Column(db.Date, nullable=False, default=datetime.date.today)
    notes         = db.Column(db.String(255), nullable=True)
    created_at    = db.Column(db.DateTime, default=datetime.datetime.utcnow, nullable=False)

    def to_dict(self):
        return {
            'id':           self.id,
            'title':        self.title,
            'category':     self.category,
            'amount':       round(float(self.amount or 0), 2),
            'expense_date': self.expense_date.isoformat() if self.expense_date else '',
            'notes':        self.notes or '',
        }


class ContactInquiry(db.Model):
    """Stores contact form submissions from the public Contact Us page."""
    __tablename__ = 'contact_inquiry'

    id           = db.Column(db.Integer, primary_key=True)
    name         = db.Column(db.String(120), nullable=False)
    email        = db.Column(db.String(160), nullable=False)
    organization = db.Column(db.String(160), nullable=True)
    topic        = db.Column(db.String(80), nullable=False, default='General Inquiry')
    message      = db.Column(db.Text, nullable=False)
    created_at   = db.Column(db.DateTime, default=datetime.datetime.utcnow, nullable=False)

    def to_dict(self):
        return {
            'id':           self.id,
            'name':         self.name,
            'email':        self.email,
            'organization': self.organization or '',
            'topic':        self.topic,
            'message':      self.message,
            'created_at':   self.created_at.isoformat() if self.created_at else '',
        }


class DoctorReview(db.Model):
    """Patient and peer reviews for CareConnect doctors."""
    __tablename__ = 'doctor_review'

    id            = db.Column(db.Integer, primary_key=True)
    doctor_name   = db.Column(db.String(140), nullable=False)
    reviewer_name = db.Column(db.String(120), nullable=False)
    reviewer_city = db.Column(db.String(80), nullable=True, default='Pune')
    rating        = db.Column(db.Integer, nullable=False, default=5)
    comment       = db.Column(db.Text, nullable=False)
    created_at    = db.Column(db.DateTime, default=datetime.datetime.utcnow, nullable=False)

    def to_dict(self):
        return {
            'id':            self.id,
            'doctor_name':   self.doctor_name,
            'reviewer_name': self.reviewer_name,
            'reviewer_city': self.reviewer_city or 'Pune',
            'rating':        self.rating,
            'comment':       self.comment,
            'created_at':    self.created_at.isoformat() if self.created_at else '',
        }
