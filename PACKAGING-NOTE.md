# Later Mac packaging (not merged into this public copy)

A separate Bambu2FF 4.4 macOS packaging line exists on the Mac (September 16–19, 2026). It adds slice preflight, Finder thumbnails, and a signed universal app candidate. 36 tests pass on that tree.

It is based on an earlier commit and does **not** include `install_4head_presets.py`, `SETUP.md`, `NOTES.md`, or `shellsplit.py` from the September 6 head 3/4 merge that this folder is built from.

Do not publish the 4.4 app as the working public version until that line is rebased onto this converter and re-tested. User `.3mf` files, `artifacts/`, `output/`, `PRODUCTION_AUDIT.md`, and `SOLUTION.md` stay private.
