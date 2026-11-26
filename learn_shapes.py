#!/usr/bin/env python3
"""
Ask Flash Studio which settings it actually understands, and what shape each
one has.

Builds the pure-Flashforge test project (no Bambu input anywhere), slices it
headlessly, and reads the CONFIG_BLOCK the slicer writes into the G-code. That
block is the slicer's own normalised view of a valid project, so it is the
authority on two things the Bambu file cannot answer:

  * which keys exist at all -- anything absent is Bambu-only and must be dropped
  * which keys are per-filament vectors and which are plain scalars

Writes orca_shapes.json next to this script. Re-run it after a Flash Studio
update.
"""

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bambu2ff as B                                          # noqa: E402
import maketest                                               # noqa: E402

SLICER = Path("C:/Program Files/Flashforge/Flash Studio Desktop/flash studio.exe")


def _count(val, n_ext):
    """How many entries the slicer wrote for one setting.

    Numeric vectors are comma separated, string vectors (filament_colour,
    filament_settings_id, ...) are semicolon separated, and free-text settings
    such as machine_start_gcode are quoted and may contain either character --
    so only split a value that is plainly a list of short tokens."""
    if val.startswith('"'):
        # a quoted list, e.g.  "Generic PLA";"Generic PLA";...
        return val.count('";"') + 1
    for sep in (",", ";"):
        parts = val.split(sep)
        if len(parts) > 1 and all(len(p) <= 48 for p in parts):
            if len(parts) == n_ext:
                return n_ext
            if sep == ",":
                return len(parts)
    return 1


def parse_config_block(gcode, n_ext):
    shapes = {}
    for line in gcode.open(errors="replace"):
        m = re.match(r"^; ([a-z_0-9]+) = (.*)$", line.rstrip("\n"))
        if not m:
            continue
        shapes[m.group(1)] = _count(m.group(2), n_ext)
    return shapes


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-p", "--printer", default="Flashforge Creator 5 Pro 0.4 nozzle")
    ap.add_argument("-s", "--process", default="0.20mm Standard @FF C5")
    ap.add_argument("--slicer", default=str(SLICER))
    ap.add_argument("-o", "--output", default=str(HERE / "orca_shapes.json"))
    ap.add_argument("--from-project", metavar="3MF",
                    help="learn from a real Flash Studio project instead of a "
                         "synthetic probe -- a project the app itself saved for "
                         "this printer is the best authority there is")
    a = ap.parse_args(argv)

    slicer = Path(a.slicer)
    if not slicer.is_file():
        raise SystemExit("slicer not found: %s" % slicer)

    lib = B.find_library()
    n_ext = len(lib.flat("machine", a.printer)["nozzle_diameter"])

    if a.from_project:
        import zipfile
        cfg = json.loads(zipfile.ZipFile(a.from_project).read(
            "Metadata/project_settings.config").decode("utf-8"))
        shapes = {k: (len(v) if isinstance(v, list) else 1)
                  for k, v in cfg.items()}
        doc = {"printer": cfg.get("printer_settings_id", a.printer),
               "process": cfg.get("print_settings_id", a.process),
               "extruders": n_ext,
               "source": Path(a.from_project).name,
               "shapes": shapes,
               "defaults": cfg}
        Path(a.output).write_text(json.dumps(doc, indent=2, sort_keys=True),
                                  encoding="utf-8")
        print("%s" % a.output)
        print("  %d settings from %s, %d of them per-filament"
              % (len(shapes), doc["source"],
                 sum(1 for v in shapes.values() if v == n_ext)))
        return 0

    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        probe = td / "probe.3mf"
        maketest.main(["-o", str(probe), "-p", a.printer, "-s", a.process])
        out = td / "g"
        out.mkdir()
        r = subprocess.run([str(slicer), "--slice", "0", "--outputdir", str(out),
                            str(probe)], capture_output=True, text=True, timeout=900)
        gcodes = sorted(out.glob("*.gcode"))
        if not gcodes:
            sys.stderr.write(r.stdout + r.stderr)
            raise SystemExit("probe slice produced no G-code")
        shapes = parse_config_block(gcodes[0], n_ext)

    doc = {
        "printer": a.printer,
        "process": a.process,
        "extruders": n_ext,
        "shapes": shapes,
    }
    Path(a.output).write_text(json.dumps(doc, indent=2, sort_keys=True),
                              encoding="utf-8")
    vec = sum(1 for v in shapes.values() if v == n_ext)
    print("%s" % a.output)
    print("  %d settings known to Flash Studio, %d of them per-filament"
          % (len(shapes), vec))
    return 0


if __name__ == "__main__":
    sys.exit(main())
