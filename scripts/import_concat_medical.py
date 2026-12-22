"""Import QuyenAnhDE/Concat_medical (data/concat_medical.csv) into SQLite with FTS5."""
import csv
import os
import re
import sqlite3

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CSV_PATH = os.path.join(BASE_DIR, 'data', 'concat_medical.csv')
DB_PATH = os.path.join(BASE_DIR, 'instance', 'app.db')


def extract_topic(question: str) -> str:
    q = (question or '').strip()
    m = re.match(r'^What is the treatment for\s+(.+?)\??$', q, re.IGNORECASE)
    return m.group(1).strip() if m else q


def extract_treatment(context: str) -> str:
    c = (context or '').strip()
    m = re.search(r'the recommended treatment is\s+(.+?)\.?$', c, re.IGNORECASE)
    return m.group(1).strip() if m else c


def main():
    if not os.path.exists(CSV_PATH):
        raise FileNotFoundError(f'Missing {CSV_PATH}')

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    cur.execute('DROP TABLE IF EXISTS medical_knowledge_fts')
    cur.execute('DROP TABLE IF EXISTS medical_knowledge')

    cur.execute('''
        CREATE TABLE medical_knowledge (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            topic TEXT NOT NULL,
            entry_type TEXT NOT NULL,
            question TEXT NOT NULL,
            treatment TEXT NOT NULL,
            context TEXT NOT NULL
        )
    ''')
    cur.execute('''
        CREATE VIRTUAL TABLE medical_knowledge_fts USING fts5(
            topic, treatment, context,
            content='medical_knowledge',
            content_rowid='id'
        )
    ''')

    rows = []
    with open(CSV_PATH, 'r', encoding='utf-8', errors='replace', newline='') as f:
        reader = csv.DictReader(f)
        for row in reader:
            question = (row.get('question') or '').strip()
            context = (row.get('context') or '').strip()
            if not question or not context:
                continue
            topic = extract_topic(question)
            treatment = extract_treatment(context)
            entry_type = 'condition' if 'when suffering from ' in context.lower() else 'symptoms'
            rows.append((topic, entry_type, question, treatment, context))

    cur.executemany(
        'INSERT INTO medical_knowledge (topic, entry_type, question, treatment, context) VALUES (?, ?, ?, ?, ?)',
        rows,
    )
    cur.execute("INSERT INTO medical_knowledge_fts(medical_knowledge_fts) VALUES ('rebuild')")
    conn.commit()
    count = cur.execute('SELECT COUNT(*) FROM medical_knowledge').fetchone()[0]
    conn.close()
    print(f'Imported {count} medical_knowledge rows with FTS5 index into {DB_PATH}')


if __name__ == '__main__':
    main()
