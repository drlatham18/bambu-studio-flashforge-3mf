#!/usr/bin/env python3
"""
Install user filament presets that let all four toolheads be used in Manual
filament-map mode.

Why this exists
---------------
Flash Studio's GUI runs Slic3r::GUI::PartPlate::check_filament_printable before
it will slice. The check is, per filament used on the plate:

    filament_printable[i] >> (filament_map[i] - 1) & 1

and it only runs when the filament map mode is Manual. No Flashforge filament
profile defines `filament_printable` at all -- the only profiles in the whole
installation that do are Bambu's dual-nozzle H2D TPU presets -- so on a Creator
5 Pro it falls back to the built-in default of 3, i.e. "heads 1 and 2 only".
Assign a filament to head 3 or head 4 and the GUI refuses with

    The right nozzle can not print PLA.

("right" is just the code's name for any head that is not head 1.)

The value cannot be fixed from a project file: Flash Studio re-reads every
per-filament setting from the filament preset when it opens a project, and
throws away what the .3mf said. So it has to be fixed in a preset.

This writes one user preset per compatible system filament preset, inheriting
everything and overriding only `filament_printable`. Nothing existing is
modified; the new presets are additive and `--uninstall` removes them again.

    python install_4head_presets.py --dry-run
    python install_4head_presets.py
    python install_4head_presets.py --uninstall

Close Flash Studio first -- it rewrites its user preset directory on exit.
"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bambu2ff as B                                          # noqa: E402

SUFFIX = " 4H"
ROOT = Path(os.environ.get("APPDATA", "")) / "Orca-Flashforge"


def user_dirs():
    """Every profile directory Flash Studio reads user presets from. There is
    one per logged-in account plus a "default" for when nobody is logged in,
    and the app only sees the one matching the current login -- so write all of
    them rather than guessing which is live."""
    base = ROOT / "user"
    if not base.is_dir():
        raise SystemExit("no user profile directory at %s" % base)
    out = [d / "filament" for d in base.iterdir() if d.is_dir()]
    if not out:
        raise SystemExit("no user profiles under %s" % base)
    return out


def compatible_presets(lib, machine_name):
    """System filament presets this printer can actually use."""
    out = []
    for name in lib.names("filament"):
        if name.endswith(SUFFIX):
            continue
        try:
            d = lib.raw("filament", name)
        except KeyError:
            continue
        if d.get("instantiation") != "true":
            continue
        if machine_name in (d.get("compatible_printers") or []):
            out.append((name, d))
    return sorted(out)


def build(name, src, mask):
    return {
        "type": "filament",
        "name": name + SUFFIX,
        "inherits": name,
        "from": "User",
        "instantiation": "true",
        "is_custom_defined": "0",
        "version": src.get("version", "2.3.0.0"),
        "filament_printable": [str(mask)],
    }


def main(argv=None):
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-p", "--printer",
                    default="Flashforge Creator 5 Pro 0.4 nozzle")
    ap.add_argument("--profiles")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--uninstall", action="store_true")
    a = ap.parse_args(argv)

    targets = user_dirs()

    if a.uninstall:
        n = 0
        for d in targets:
            for p in d.glob("*%s.json" % SUFFIX):
                print("  remove %s" % p)
                if not a.dry_run:
                    p.unlink()
                n += 1
        print("removed %d preset(s)" % n)
        return 0

    lib = B.find_library(a.profiles)
    machine = lib.flat("machine", a.printer)
    heads = len(machine["nozzle_diameter"])
    mask = (1 << heads) - 1
    presets = compatible_presets(lib, a.printer)
    if not presets:
        raise SystemExit("no filament presets list %r as compatible" % a.printer)

    print("printer: %s (%d toolheads -> filament_printable = %d)"
          % (a.printer, heads, mask))
    print("writing %d preset(s) into %d user profile(s)"
          % (len(presets), len(targets)))

    written = 0
    for d in targets:
        if not a.dry_run:
            d.mkdir(parents=True, exist_ok=True)
        for name, src in presets:
            doc = build(name, src, mask)
            p = d / ("%s.json" % doc["name"])
            if not a.dry_run:
                p.write_text(json.dumps(doc, indent=4, ensure_ascii=False),
                             encoding="utf-8")
            written += 1
        print("  %s" % d)
    for name, _ in presets:
        print("    %s%s" % (name, SUFFIX))
    print("%s %d file(s)" % ("would write" if a.dry_run else "wrote", written))
    if not a.dry_run:
        print("\nRestart Flash Studio, then pick the '%s' filaments for the "
              "slots you want on heads 3 and 4." % SUFFIX.strip())
    return 0


if __name__ == "__main__":
    sys.exit(main())
