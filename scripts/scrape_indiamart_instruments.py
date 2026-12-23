#!/usr/bin/env python3
"""Scrape IndiaMART surgical instrument listings into a local JSON catalogue.

Usage:
    python scripts/scrape_indiamart_instruments.py

The scraper starts from the public surgical-forceps directory page, collects
the related instrument sub-category pages, then downloads each category's page 1
listing (28 products per category, including related products shown by the
listing widget). Output: static/data/marketplace/indiamart_instruments.json
"""
import concurrent.futures
import json
import os
import re
import time
from datetime import datetime, timezone

import requests

BASE = 'https://dir.indiamart.com'
SEED_URL = f'{BASE}/indianexporters/surgical-forceps.html'
OUT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    'static', 'data', 'marketplace', 'indiamart_instruments.json',
)
HEADERS = {
    'User-Agent': (
        'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 '
        '(KHTML, like Gecko) Chrome/120.0 Safari/537.36'
    ),
    'Accept-Language': 'en-IN,en;q=0.9',
}


def extract_state(html):
    m = re.search(r'window\.__INITIAL_STATE__\s*=\s*(\{.*?\});var sugg', html, re.S)
    if not m:
        m = re.search(r'window\.__INITIAL_STATE__\s*=\s*(\{.*?\})\s*;', html, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except Exception:
        return None


def parse_price(p):
    raw = str(p or '').strip()
    if not raw:
        return None
    cleaned = raw.replace(',', '')
    m = re.search(r'(\d+(?:\.\d+)?)', cleaned)
    return float(m.group(1)) if m else None


def parse_specs(isq):
    specs = {}
    if isinstance(isq, list):
        for row in isq:
            if not isinstance(row, dict):
                continue
            key = (row.get('MASTER_DESC') or '').strip()
            val = (row.get('OPTIONS_DESC') or '').strip()
            if key and val:
                specs[key] = val
    return specs


def normalize_product(raw, page_cat, page_url):
    name = (raw.get('p_nm') or raw.get('f_nm') or '').strip()
    if not name:
        return None
    price_text = (raw.get('pr') or raw.get('std_pr') or '').strip()
    price = parse_price(raw.get('prd_price') or price_text)
    specs = parse_specs(raw.get('isq'))
    spec_text = '; '.join(f'{k}: {v}' for k, v in specs.items())
    return {
        'name': name,
        'model': (raw.get('f_nm') or '').strip(),
        'category_page': page_cat,
        'category_url': page_url,
        'price': price,
        'price_text': price_text,
        'currency': 'INR',
        'supplier': (raw.get('CMP') or '').strip(),
        'supplier_city': (raw.get('city') or '').strip(),
        'supplier_url': (raw.get('s_url') or '').strip(),
        'supplier_years': (raw.get('m_sn') or '').strip(),
        'supplier_rating': raw.get('wt_avg'),
        'product_url': (raw.get('p_url') or '').strip(),
        'image_url': (raw.get('photo') or '').strip(),
        'specs': specs,
        'specification': spec_text,
        'description': (raw.get('ds') or '').strip(),
        'source_id': raw.get('disp_id') or raw.get('srch_id'),
    }


def fetch_json(session, url, retries=2):
    for attempt in range(retries + 1):
        try:
            r = session.get(url, headers=HEADERS, timeout=25)
            if r.status_code == 200:
                st = extract_state(r.text)
                if st is not None:
                    return st
        except Exception:
            pass
        if attempt < retries:
            time.sleep(0.4 * (attempt + 1))
    return None


def main():
    session = requests.Session()
    print('Fetching seed directory page...')
    seed_state = fetch_json(session, SEED_URL)
    if not seed_state:
        raise SystemExit('Could not fetch seed directory page')

    categories = {}
    for bucket in ('mcats', 'othermcat', 'genericmcat'):
        for entry in seed_state.get(bucket) or []:
            stack = [entry]
            while stack:
                item = stack.pop()
                slug = (item.get('fname') or '').strip()
                if slug and slug not in categories:
                    categories[slug] = {
                        'slug': slug,
                        'name': (item.get('name') or '').strip(),
                        'indiamart_id': item.get('id'),
                        'listing_count': item.get('prod-map-total'),
                    }
                for child in item.get('child_mcat') or []:
                    stack.append(child)

    # Keep high-value forceps/instrument pages first; all discovered slugs are crawled.
    ordered = sorted(categories.values(), key=lambda c: -(int(c.get('listing_count') or 0)))
    print(f'Discovered {len(ordered)} instrument categories')

    products_by_key = {}
    successful = 0
    failed = []

    def crawl(cat):
        st = fetch_json(session, f"{BASE}/impcat/{cat['slug']}.html")
        if not st:
            return cat['slug'], None, None
        page_name = (st.get('mcatname') or st.get('title') or cat['name']).strip()
        page_url = f"{BASE}/impcat/{cat['slug']}.html"
        rows = []
        for raw in st.get('data') or []:
            rows.append(raw)
            for extra in raw.get('more_prod') or []:
                if isinstance(extra, dict):
                    rows.append(extra)
        norm = []
        for raw in rows:
            item = normalize_product(raw, page_name, page_url)
            if item:
                item['category_slug'] = cat['slug']
                item['category_name'] = cat['name']
                norm.append(item)
        return cat['slug'], norm, page_name

    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(crawl, c) for c in ordered]
        for idx, fut in enumerate(concurrent.futures.as_completed(futures), 1):
            slug, items, page_name = fut.result()
            if items is None:
                failed.append(slug)
            else:
                successful += 1
                for item in items:
                    key = item.get('product_url') or f"{item['name']}|{item['supplier']}|{item['category_slug']}"
                    existing = products_by_key.get(key)
                    if existing is None:
                        products_by_key[key] = item
                    else:
                        # Keep the record with more specifications / price available
                        if len(item.get('specification') or '') > len(existing.get('specification') or ''):
                            products_by_key[key] = item
            if idx % 25 == 0 or idx == len(ordered):
                print(f'  crawled {idx}/{len(ordered)} pages | unique products: {len(products_by_key)} | {time.time()-t0:.1f}s')

    products = list(products_by_key.values())
    print(f'Done: {successful} pages ok, {len(failed)} failed, {len(products)} unique products')

    payload = {
        'title': 'IndiaMART Surgical Instruments & Equipment Directory',
        'source_url': SEED_URL,
        'scraped_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'pages_crawled': successful,
        'pages_failed': failed,
        'categories': [
            {**c, 'crawled': c['slug'] not in failed} for c in ordered
        ],
        'product_count': len(products),
        'products': products,
    }
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, 'w', encoding='utf-8') as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
        f.write('\n')
    print(f'Wrote {OUT_PATH} ({os.path.getsize(OUT_PATH):,} bytes)')


if __name__ == '__main__':
    main()
