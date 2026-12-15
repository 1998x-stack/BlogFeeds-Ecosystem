# Task11 — immutable snapshot SQL probe

Baseline: 296c594. Migration Git blob: 1151d8e3dd75e4b86e0724e283c7a589cb0b4756 (verified using local git hash-object against exact remote tree). SQLite 3.46.1, in-memory minimal v3 shape (article_versions/raw_objects/extraction_attempts), not a full checkout.

| Probe | Observed result |
|---|---|
| Query snapshots before migration | RED: no such table |
| Execute exact migration SQL | PASS |
| Current pointer A → B → A, retain both rows | PASS |
| UPDATE / DELETE / REPLACE snapshot and block (6 checks) | rejected, immutable trigger |
| Cross-version current pointer | rejected, FK |
| Cross-version extraction attempt | rejected, trigger |
| Out-of-bounds block ordinal | rejected, trigger |
| integrity_check / foreign_key_check | ok / [] |
| VACUUM INTO temp DB, read historical B and integrity | PASS |

These are SQL-only probes, not pytest of Python snapshot service, migration hook, extractor or actual repository. Full local checkout blocked by DNS (git ls-remote github.com). Added repository regression tests; exact-head CI remains authority, first round Ruff reported 3 E501 errors and has been patched without weakening lint. Real 92-source quality and full backup/FTS gates remain NOT RUN; G2 NOT COMPLETE.
