"""Import QuyenAnhDE/Diseases_Symptoms (data/Diseases_Symptoms.csv) into SQLite with FTS5."""
import csv
import os
import sqlite3

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CSV_PATH = os.path.join(BASE_DIR, 'data', 'Diseases_Symptoms.csv')
DB_PATH = os.path.join(BASE_DIR, 'instance', 'app.db')


def main():
    if not os.path.exists(CSV_PATH):
        raise FileNotFoundError(f'Missing {CSV_PATH}')

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    cur.execute('DROP TABLE IF EXISTS disease_symptom_fts')
    cur.execute('DROP TABLE IF EXISTS disease_symptom')

    cur.execute('''
        CREATE TABLE disease_symptom (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT,
            name TEXT NOT NULL,
            symptoms TEXT NOT NULL,
            treatments TEXT NOT NULL
        )
    ''')
    cur.execute('''
        CREATE VIRTUAL TABLE disease_symptom_fts USING fts5(
            name, symptoms, treatments,
            content='disease_symptom',
            content_rowid='id'
        )
    ''')

    rows = []
    with open(CSV_PATH, 'r', encoding='utf-8', errors='replace', newline='') as f:
        reader = csv.DictReader(f)
        for row in reader:
            code = (row.get('Code') or '').strip()
            name = (row.get('Name') or '').strip()
            symptoms = (row.get('Symptoms') or '').strip()
            treatments = (row.get('Treatments') or '').strip()
            if not name:
                continue
            rows.append((code, name, symptoms, treatments))

    cur.executemany(
        'INSERT INTO disease_symptom (code, name, symptoms, treatments) VALUES (?, ?, ?, ?)',
        rows,
    )
    cur.execute("INSERT INTO disease_symptom_fts(disease_symptom_fts) VALUES ('rebuild')")
    conn.commit()
    count = cur.execute('SELECT COUNT(*) FROM disease_symptom').fetchone()[0]
    conn.close()
    print(f'Imported {count} disease_symptom rows with FTS5 index into {DB_PATH}')


if __name__ == '__main__':
    main()
