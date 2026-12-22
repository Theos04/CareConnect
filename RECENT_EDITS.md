# Recent Edits

## 2026-12-21 — Doctor Website Builder & Public Templates

Added template-driven personal websites for doctors so they can enter their practice details in a form, preview the layout live, and publish a shareable public page at `/dr/<slug>`.

### Added Files
- `migrations/versions/b2c3d4e5f6a7_add_doctor_website.py` — Alembic migration creating the `doctor_website` table and slug index.
- `templates/doctor_website_builder.html` — Doctor-only builder UI with visual template cards, sample demo links, accent color presets/custom picker, tabbed form (`Identity`, `About & Services`, `Contact & Hours`), split-screen live preview (Desktop/Mobile toggle), publish/draft toggle, and copyable public link.
- `templates/doctor_sites/classic_clinical.html` — Standalone responsive template (*Classic Clinical*): crisp clinical layout with serif headings, credentials cards, services grid, and office hours table.
- `templates/doctor_sites/modern_editorial.html` — Standalone responsive template (*Modern Editorial*): warm cream boutique aesthetic with Playfair Display typography, arched portrait frame, and numbered care offerings.
- `templates/doctor_sites/executive_dark.html` — Standalone responsive template (*Executive Dark*): high-contrast dark theme with glass cards, Space Grotesk headings, and metrics strip.

### Modified Files
- `models.py` — Added `DoctorWebsite` model with structured parsing helpers (`parse_services`, `parse_hours`, `parse_testimonials`), monogram `initials`, `accent_rgb`, and `to_template_data()`.
- `app.py` — Added `DOCTOR_SITE_TEMPLATES`, `_ACCENT_PRESETS`, sanitization helpers (`_slugify_site`, `_safe_url`, `_safe_hex`), and routes:
  - `GET/POST /doctor/website` — Website builder form (doctor-only, prefilled from user/profile on first visit)
  - `POST /doctor/website/preview` — Unsaved live preview (CSRF-protected, `60 per minute` rate limit)
  - `GET /doctor/website/templates/<template_id>/demo` — Sample template preview
  - `GET /dr/<slug>` — Public doctor website (supports draft protection and owner `?template=<id>` preview)
- `templates/doctor_home.html` — Added **My Website** button to the dashboard action bar linking to `/doctor/website`.
- `instance/app.db` — Auto-created the `doctor_website` table via `db.create_all()`.

### Notes
- Verified demo previews, RBAC, prefill, unsaved live preview, save/publish, XSS escaping, URL sanitization, duplicate slug rejection, draft visibility, owner template switching, minimal-fields rendering across all three templates, and CSRF enforcement.
- Pre-existing merge conflict markers (`<<<<<<< HEAD` / `>>>>>>>`) remain in `templates/doctor_home.html` outside the edited action bar and were left untouched.
