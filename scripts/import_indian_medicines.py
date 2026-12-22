#!/usr/bin/env python3
"""
Import the Indian Medicine Dataset CSV into CareConnect's SQLite database
and build an FTS5 full-text search index (`medicine_fts`) for fast queries.

Source dataset:
  https://github.com/junioralive/Indian-Medicine-Dataset/blob/main/DATA/indian_medicine_data.csv

Usage:
  .venv/bin/python scripts/import_indian_medicines.py
  .venv/bin/python scripts/import_indian_medicines.py --csv data/indian_medicine_data.csv
  .venv/bin/python scripts/import_indian_medicines.py --reset
  .venv/bin/python scripts/import_indian_medicines.py --limit 5000
"""

import argparse
import csv
import os
import re
import sqlite3
import sys
import time
import urllib.request

DEFAULT_CSV_URL = (
    'https://raw.githubusercontent.com/junioralive/'
    'Indian-Medicine-Dataset/main/DATA/indian_medicine_data.csv'
)
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_CSV_PATH = os.path.join(BASE_DIR, 'data', 'indian_medicine_data.csv')
DEFAULT_DB_PATH = os.path.join(BASE_DIR, 'instance', 'app.db')

# Ordered dosage-form detection patterns
DOSAGE_FORM_PATTERNS = [
    ('Inhaler', r'\binhaler|rotacap|respule|nebuli[sz]'),
    ('Injection', r'\binjection|\binj\b|\bvial|\bampoule|\bprefilled syringe|\binfusion'),
    ('Eye/Ear Drops', r'\beye drop|\bear drop|\bophthalmic|\botic\b|\bnasal drop|\bnasal spray'),
    ('Drops', r'\bdrop'),
    ('Syrup', r'\bsyrup'),
    ('Suspension', r'\bsuspension|\bsusp\b'),
    ('Tablet', r'\btablet|\btab\b|\bdt\b|\bsr\b|\ber\b|\bmd\b'),
    ('Capsule', r'\bcapsule|\bcap\b|\bsoftgel'),
    ('Cream', r'\bcream'),
    ('Ointment', r'\bointment|\boint\b'),
    ('Gel', r'\bgel\b'),
    ('Lotion', r'\blotion'),
    ('Spray', r'\bspray'),
    ('Solution', r'\bsolution|\bliquid|\belixir|\bmouthwash|\bgargle'),
    ('Powder', r'\bpowder|\bsachet|\bgranule'),
    ('Soap/Wash', r'\bsoap|\bshampoo|\bwash\b|\bcleanser'),
    ('Patch', r'\bpatch'),
    ('Suppository', r'\bsuppository|\bpessary'),
]
_DOSAGE_REGEXES = [(label, re.compile(pat, re.I)) for label, pat in DOSAGE_FORM_PATTERNS]

# Composition / name keyword rules for therapeutic categories (first match wins)
CATEGORY_RULES = [
    ('Antibiotics', r'amoxy?cillin|azithromycin|cefixime|cefpodoxime|cefuroxime|ceftriaxone|cephalexin|'
                    r'ciprofloxacin|levofloxacin|ofloxacin|moxifloxacin|doxycycline|clindamycin|'
                    r'metronidazole|ornidazole|tinidazole|linezolid|meropenem|piperacillin|'
                    r'amikacin|gentamicin|clarithromycin|erythromycin|vancomycin|nitrofurantoin|'
                    r'co-trimoxazole|sulfamethoxazole|penicillin|tetracycline|rifampicin|clavulanic'),
    ('Antifungal & Antiviral', r'fluconazole|itraconazole|ketoconazole|terbinafine|clotrimazole|'
                               r'voriconazole|miconazole|acyclovir|valacyclovir|oseltamivir|'
                               r'remdesivir|favipiravir|tenofovir|sofosbuvir|albendazole|ivermectin'),
    ('Pain & Fever', r'paracetamol|acetaminophen|ibuprofen|diclofenac|aceclofenac|nimesulide|'
                     r'naproxen|ketorolac|tramadol|tapentadol|mefenamic|etoricoxib|celecoxib|'
                     r'aspirin|piroxicam|meloxicam|thiocolchicoside|chlorzoxazone|serratiopeptidase'),
    ('Allergy & Respiratory', r'cetirizine|levocetirizine|fexofenadine|loratadine|desloratadine|'
                              r'montelukast|pheniramine|chlorpheniramine|hydroxyzine|bilastine|'
                              r'salbutamol|levosalbutamol|budesonide|formoterol|fluticasone|'
                              r'ipratropium|tiotropium|ambroxol|bromhexine|guaifenesin|'
                              r'dextromethorphan|terbutaline|acebrophylline|theophylline|oxymetazoline|'
                              r'azelastine|mometasone|phenylephrine'),
    ('Cardiac & BP', r'atorvastatin|rosuvastatin|simvastatin|amlodipine|telmisartan|losartan|'
                     r'olmesartan|valsartan|ramipril|enalapril|lisinopril|metoprolol|atenolol|'
                     r'bisoprolol|nebivolol|carvedilol|propranolol|clopidogrel|ticagrelor|'
                     r'warfarin|rivaroxaban|apixaban|furosemide|torasemide|spironolactone|'
                     r'hydrochlorothiazide|chlorthalidone|diltiazem|verapamil|nifedipine|'
                     r'cilnidipine|nitroglycerin|isosorbide|digoxin|amiodarone|fenofibrate'),
    ('Diabetes', r'metformin|glimepiride|gliclazide|glipizide|sitagliptin|vildagliptin|'
                 r'linagliptin|teneligliptin|dapagliflozin|empagliflozin|canagliflozin|'
                 r'pioglitazone|voglibose|acarbose|insulin|liraglutide|semaglutide|repaglinide'),
    ('Gastrointestinal', r'pantoprazole|omeprazole|esomeprazole|rabeprazole|lansoprazole|'
                         r'famotidine|ranitidine|domperidone|ondansetron|itopride|levosulpiride|'
                         r'sucralfate|simethicone|loperamide|racecadotril|lactulose|bisacodyl|'
                         r'polyethylene glycol|ors\b|electrolyte|probiotic|saccharomyces|'
                         r'magnesium hydroxide|aluminium hydroxide|alginate|dicyclomine|drotaverine|'
                         r'ursodeoxycholic|mesalamine|rifaximin|pancreatin'),
    ('Mental Health & Neuro', r'escitalopram|sertraline|fluoxetine|paroxetine|venlafaxine|'
                              r'duloxetine|amitriptyline|nortriptyline|bupropion|mirtazapine|'
                              r'clonazepam|alprazolam|lorazepam|diazepam|zolpidem|etizolam|'
                              r'risperidone|olanzapine|quetiapine|aripiprazole|haloperidol|'
                              r'levetiracetam|phenytoin|carbamazepine|oxcarbazepine|valproate|'
                              r'pregabalin|gabapentin|lamotrigine|donepezil|memantine|betahistine|'
                              r'sumatriptan|rizatriptan|flunarizine|levodopa|pramipexole'),
    ('Vitamins & Supplements', r'vitamin|cholecalciferol|ergocalciferol|methylcobalamin|'
                               r'cyanocobalamin|folic acid|calcium|ferrous|iron\b|zinc|magnesium|'
                               r'biotin|niacinamide|pyridoxine|thiamine|riboflavin|omega|'
                               r'coenzyme|multivitamin|l-carnitine|glucosamine|collagen|lycopene|'
                               r'protein|electrolyte'),
    ('Skin Care', r'adapalene|tretinoin|benzoyl peroxide|salicylic|clobetasol|betamethasone|'
                  r'hydrocortisone|mupirocin|fusidic|tacrolimus|pimecrolimus|permethrin|'
                  r'minoxidil|niacinamide|hydroquinone|azelaic|kojic|calamine|moisturiz|'
                  r'allantoin|urea|zinc oxide|silver sulfadiazine|povidone iodine'),
    ('Eye & Ear Care', r'moxifloxacin.*eye|tobramycin|timolol|latanoprost|brimonidine|'
                       r'carboxymethylcellulose|polyethylene glycol.*eye|cyclopentolate|'
                       r'tropicamide|neomycin.*ear|ofloxacin.*ear|artificial tear'),
    ('Hormones & Thyroid', r'levothyroxine|thyroxine|carbimazole|propylthiouracil|'
                           r'prednisolone|methylprednisolone|dexamethasone|deflazacort|'
                           r'progesterone|estradiol|ethinyl|levonorgestrel|testosterone|'
                           r'clomiphene|letrozole|finasteride|tamsulosin|silodosin|sildenafil|tadalafil'),
    ('Oncology & Specialty', r'imatinib|gefitinib|erlotinib|paclitaxel|docetaxel|cisplatin|'
                             r'carboplatin|methotrexate|tamoxifen|rituximab|trastuzumab|'
                             r'bevacizumab|cyclosporine|mycophenolate|azathioprine|adalimumab'),
]
_CATEGORY_REGEXES = [(label, re.compile(pat, re.I)) for label, pat in CATEGORY_RULES]

# OTC heuristic (conservative: only mark clearly OTC-like formulations as OTC)
_OTC_REGEX = re.compile(
    r'paracetamol|acetaminophen|ibuprofen|vitamin|cholecalciferol|calcium|folic acid|'
    r'zinc|ors\b|multivitamin|omega|calamine|salicylic|antacid|aluminium hydroxide|'
    r'magnesium hydroxide|simethicone|cetirizine|loratadine|fexofenadine|carboxymethylcellulose|'
    r'povidone iodine|glycerin|cough|lozenge|electrolyte|probiotic|biotin|collagen',
    re.I,
)
_RX_OVERRIDE_REGEX = re.compile(
    r'injection|\binj\b|antibiotic|amoxy?cillin|azithromycin|cefixime|ciprofloxacin|'
    r'tramadol|clonazepam|alprazolam|diazepam|lorazepam|zolpidem|etizolam|'
    r'metformin|insulin|glimepiride|atorvastatin|amlodipine|telmisartan|'
    r'prednisolone|dexamethasone|betamethasone|clobetasol|sildenafil|tadalafil|'
    r'imatinib|methotrexate|warfarin|codeine|morphine|pregabalin|gabapentin',
    re.I,
)

_STRENGTH_REGEX = re.compile(r'\(([^)]+)\)')
_WS_REGEX = re.compile(r'\s+')


def clean_text(val):
    if val is None:
        return ''
    return _WS_REGEX.sub(' ', str(val)).strip()


def detect_dosage_form(name, pack_size_label):
    combined = f'{pack_size_label} {name}'
    for label, rx in _DOSAGE_REGEXES:
        if rx.search(combined):
            return label
    return 'Other'


def detect_category(name, composition, dosage_form):
    haystack = f'{composition} {name}'
    if dosage_form == 'Eye/Ear Drops':
        return 'Eye & Ear Care'
    for label, rx in _CATEGORY_REGEXES:
        if rx.search(haystack):
            return label
    if dosage_form in ('Cream', 'Ointment', 'Gel', 'Lotion', 'Soap/Wash'):
        return 'Skin Care'
    return 'General Medicine'


def is_rx_required(name, composition, dosage_form):
    haystack = f'{composition} {name}'
    if dosage_form in ('Injection', 'Inhaler'):
        return 1
    if _RX_OVERRIDE_REGEX.search(haystack):
        return 1
    if _OTC_REGEX.search(haystack):
        return 0
    return 1


def extract_strength(comp1, comp2):
    parts = []
    for c in (comp1, comp2):
        if c:
            m = _STRENGTH_REGEX.search(c)
            if m:
                parts.append(clean_text(m.group(1)))
    return ' + '.join(parts)[:120]


def normalize_composition(comp1, comp2):
    parts = [p for p in (clean_text(comp1), clean_text(comp2)) if p]
    return ' + '.join(parts)[:520]


def download_csv(url, dest_path):
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    print(f'Downloading {url} -> {dest_path} ...')
    t0 = time.time()
    req = urllib.request.Request(url, headers={'User-Agent': 'CareConnect-Importer/1.0'})
    with urllib.request.urlopen(req, timeout=120) as resp, open(dest_path, 'wb') as out:
        total = 0
        while True:
            chunk = resp.read(1024 * 256)
            if not chunk:
                break
            out.write(chunk)
            total += len(chunk)
    print(f'Downloaded {total / (1024 * 1024):.2f} MB in {time.time() - t0:.1f}s')


def ensure_schema(conn):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS medicine (
            id                    INTEGER PRIMARY KEY,
            name                  VARCHAR(255) NOT NULL,
            price                 REAL,
            is_discontinued       BOOLEAN NOT NULL DEFAULT 0,
            manufacturer_name     VARCHAR(255),
            medicine_type         VARCHAR(60),
            pack_size_label       VARCHAR(150),
            short_composition1    VARCHAR(255),
            short_composition2    VARCHAR(255),
            composition           VARCHAR(520),
            dosage_form           VARCHAR(60),
            strength              VARCHAR(120),
            category              VARCHAR(80),
            prescription_required BOOLEAN NOT NULL DEFAULT 1
        )
        """
    )
    conn.execute('CREATE INDEX IF NOT EXISTS ix_med_name ON medicine (name)')
    conn.execute('CREATE INDEX IF NOT EXISTS ix_med_composition ON medicine (composition)')
    conn.execute('CREATE INDEX IF NOT EXISTS ix_med_manufacturer ON medicine (manufacturer_name)')
    conn.execute('CREATE INDEX IF NOT EXISTS ix_med_category_active ON medicine (category, is_discontinued)')
    conn.execute('CREATE INDEX IF NOT EXISTS ix_med_dosage_form ON medicine (dosage_form)')
    conn.execute('CREATE INDEX IF NOT EXISTS ix_med_price ON medicine (price)')


def rebuild_fts(conn):
    try:
        conn.execute('DROP TABLE IF EXISTS medicine_fts')
        conn.execute(
            """
            CREATE VIRTUAL TABLE medicine_fts USING fts5(
                name,
                composition,
                manufacturer_name,
                category,
                content='medicine',
                content_rowid='id',
                tokenize='unicode61 remove_diacritics 2'
            )
            """
        )
        print('Building FTS5 full-text search index...')
        t0 = time.time()
        conn.execute("INSERT INTO medicine_fts(medicine_fts) VALUES('rebuild')")
        conn.commit()
        print(f'FTS5 index built in {time.time() - t0:.1f}s')
        return True
    except sqlite3.OperationalError as exc:
        print(f'Warning: FTS5 unavailable ({exc}); falling back to B-tree/LIKE search.')
        return False


def import_csv_to_sqlite(csv_path, db_path, reset=False, limit=None, batch_size=5000):
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA synchronous=NORMAL')
    conn.execute('PRAGMA cache_size=-64000')
    ensure_schema(conn)

    if reset:
        print('Clearing existing medicine rows...')
        conn.execute('DELETE FROM medicine')
        conn.commit()

    insert_sql = """
        INSERT OR REPLACE INTO medicine (
            id, name, price, is_discontinued, manufacturer_name,
            medicine_type, pack_size_label, short_composition1, short_composition2,
            composition, dosage_form, strength, category, prescription_required
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """

    batch = []
    imported = 0
    skipped = 0
    t0 = time.time()

    with open(csv_path, 'r', encoding='utf-8', errors='replace', newline='') as f:
        reader = csv.DictReader(f)
        print('CSV columns:', reader.fieldnames)

        for row in reader:
            if limit and imported >= limit:
                break

            raw_id = clean_text(row.get('id'))
            name = clean_text(row.get('name'))
            if not raw_id or not name:
                skipped += 1
                continue

            try:
                med_id = int(raw_id)
            except ValueError:
                skipped += 1
                continue

            price_raw = (
                row.get('price(₹)')
                or row.get('price(INR)')
                or row.get('price')
                or ''
            )
            try:
                price_clean = clean_text(price_raw).replace('₹', '').replace(',', '')
                price = float(price_clean) if price_clean else None
            except ValueError:
                price = None

            disc_raw = clean_text(row.get('Is_discontinued') or row.get('is_discontinued')).lower()
            is_discontinued = 1 if disc_raw in ('true', '1', 'yes') else 0

            manufacturer = clean_text(row.get('manufacturer_name'))[:255]
            med_type = clean_text(row.get('type'))[:60]
            pack_size = clean_text(row.get('pack_size_label'))[:150]
            comp1 = clean_text(row.get('short_composition1'))[:255]
            comp2 = clean_text(row.get('short_composition2'))[:255]
            composition = normalize_composition(comp1, comp2)
            dosage_form = detect_dosage_form(name, pack_size)
            strength = extract_strength(comp1, comp2)
            category = detect_category(name, composition, dosage_form)
            rx_req = is_rx_required(name, composition, dosage_form)

            batch.append((
                med_id,
                name[:255],
                price,
                is_discontinued,
                manufacturer,
                med_type,
                pack_size,
                comp1,
                comp2,
                composition,
                dosage_form,
                strength,
                category,
                rx_req,
            ))

            if len(batch) >= batch_size:
                conn.executemany(insert_sql, batch)
                conn.commit()
                imported += len(batch)
                batch.clear()
                if imported % 50000 == 0:
                    print(f'  ...imported {imported:,} rows ({time.time() - t0:.1f}s)')

    if batch:
        conn.executemany(insert_sql, batch)
        conn.commit()
        imported += len(batch)

    elapsed = time.time() - t0
    print(f'Imported {imported:,} medicines (skipped {skipped:,}) in {elapsed:.1f}s')

    fts_ok = rebuild_fts(conn)
    conn.execute('ANALYZE')
    conn.commit()

    total_db = conn.execute('SELECT COUNT(*) FROM medicine').fetchone()[0]
    active_db = conn.execute('SELECT COUNT(*) FROM medicine WHERE is_discontinued = 0').fetchone()[0]
    top_cats = conn.execute(
        'SELECT category, COUNT(*) AS c FROM medicine GROUP BY category ORDER BY c DESC LIMIT 10'
    ).fetchall()
    top_forms = conn.execute(
        'SELECT dosage_form, COUNT(*) AS c FROM medicine GROUP BY dosage_form ORDER BY c DESC LIMIT 8'
    ).fetchall()

    print(f'\nDatabase summary ({db_path}):')
    print(f'  Total medicines : {total_db:,}')
    print(f'  Active          : {active_db:,}')
    print(f'  Discontinued    : {total_db - active_db:,}')
    print(f'  FTS5 enabled    : {fts_ok}')
    print('  Top categories  :', ', '.join(f'{c} ({n:,})' for c, n in top_cats))
    print('  Top forms       :', ', '.join(f'{d} ({n:,})' for d, n in top_forms))

    conn.close()


def main():
    parser = argparse.ArgumentParser(description='Import Indian Medicine Dataset CSV into CareConnect.')
    parser.add_argument('--url', default=DEFAULT_CSV_URL, help='Raw CSV URL to download.')
    parser.add_argument('--csv', default=DEFAULT_CSV_PATH, help='Local path to CSV file.')
    parser.add_argument('--db', default=DEFAULT_DB_PATH, help='Path to SQLite database.')
    parser.add_argument('--reset', action='store_true', help='Clear existing medicine table before import.')
    parser.add_argument('--limit', type=int, default=None, help='Optional max rows to import.')
    parser.add_argument('--force-download', action='store_true', help='Re-download CSV even if cached.')
    args = parser.parse_args()

    if args.force_download or not os.path.exists(args.csv):
        download_csv(args.url, args.csv)
    else:
        size_mb = os.path.getsize(args.csv) / (1024 * 1024)
        print(f'Using cached CSV: {args.csv} ({size_mb:.2f} MB)')

    import_csv_to_sqlite(args.csv, args.db, reset=args.reset, limit=args.limit)


if __name__ == '__main__':
    main()
