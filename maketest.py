#!/usr/bin/env python3
"""
Build a small 4-colour test print for the Flashforge Creator 5 Pro.

Four flat tiles, one per toolhead, laid out 2x2 in the middle of the bed.
Prints in minutes rather than hours, and exercises every toolchange the real
job needs: T0..T3, each with its own heat-up and park.

    python maketest.py                 -> C5Pro_4color_test.3mf
    python maketest.py -o D:\\test.3mf
"""

import argparse
import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bambu2ff as B                                          # noqa: E402

TILE = 18.0        # mm square
HEIGHT = 2.4       # mm tall  (12 layers at 0.2)
GAP = 4.0

CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
 <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
 <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
 <Default Extension="png" ContentType="image/png"/>
</Types>
"""

RELS = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
 <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>
"""


def box_mesh(w, d, h):
    v = [(0, 0, 0), (w, 0, 0), (w, d, 0), (0, d, 0),
         (0, 0, h), (w, 0, h), (w, d, h), (0, d, h)]
    t = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
         (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5),
         (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    verts = "\n".join('     <vertex x="%g" y="%g" z="%g"/>' % p for p in v)
    tris = "\n".join('     <triangle v1="%d" v2="%d" v3="%d"/>' % p for p in t)
    return ("    <vertices>\n%s\n    </vertices>\n"
            "    <triangles>\n%s\n    </triangles>" % (verts, tris))


def build_model(n, bed_w, bed_h, app_tag, heads=None):
    mesh = box_mesh(TILE, TILE, HEIGHT)
    objects, items = [], []
    span = 2 * TILE + GAP
    x0 = (bed_w - span) / 2.0
    y0 = (bed_h - span) / 2.0
    heads = heads or list(range(1, n + 1))
    for oid, head in enumerate(heads, start=1):
        i = head - 1
        objects.append('  <object id="%d" type="model">\n   <mesh>\n%s\n   </mesh>\n  </object>'
                       % (oid, mesh))
        col, row = i % 2, i // 2
        tx = x0 + col * (TILE + GAP)
        ty = y0 + row * (TILE + GAP)
        items.append('  <item objectid="%d" transform="1 0 0 0 1 0 0 0 1 %g %g 0" printable="1"/>'
                     % (oid, tx, ty))
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<model unit="millimeter" xml:lang="en-US"'
            ' xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"'
            ' xmlns:BambuStudio="http://schemas.bambulab.com/package/2021">\n'
            ' <metadata name="Application">%s</metadata>\n'
            ' <resources>\n%s\n </resources>\n'
            ' <build>\n%s\n </build>\n</model>\n'
            % (app_tag, "\n".join(objects), "\n".join(items)))


def build_model_settings(n, heads=None):
    heads = heads or list(range(1, n + 1))
    objs = []
    for oid, head in enumerate(heads, start=1):
        objs.append('  <object id="%d">\n'
                    '    <metadata key="name" value="head %d"/>\n'
                    '    <metadata key="extruder" value="%d"/>\n'
                    '  </object>' % (oid, head, head))
    inst = "\n".join(
        '    <model_instance>\n'
        '      <metadata key="object_id" value="%d"/>\n'
        '      <metadata key="instance_id" value="0"/>\n'
        '    </model_instance>' % oid for oid in range(1, len(heads) + 1))
    name = ("%d colour toolhead test" % n if len(heads) == n
            else "head %s test" % "+".join(str(h) for h in heads))
    plate = ('  <plate>\n'
             '    <metadata key="plater_id" value="1"/>\n'
             '    <metadata key="plater_name" value="%s"/>\n'
             '    <metadata key="locked" value="false"/>\n'
             '    <metadata key="filament_map_mode" value="Manual"/>\n'
             '    <metadata key="filament_maps" value="%s"/>\n'
             '%s\n  </plate>'
             % (name, " ".join(str(i + 1) for i in range(n)), inst))
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<config>\n%s\n%s\n</config>\n'
            % ("\n".join(objs), plate))


# The colours the printer actually has loaded, head 1..4. These are not
# cosmetic: the "send printing task" dialog matches each sliced filament to a
# head *by colour*, and a colour no head is carrying falls back to head 1. A
# blue slot 4 against an orange head 4 came out of that dialog as heads
# 1, 2, 3, 1 -- with head 4 never engaged, which is exactly the original
# symptom. Override with --colours if the spools change.
COLOURS = ["#1B1B1B", "#FFFFFF", "#F82D29", "#F9903B"]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-o", "--output", default="C5Pro_4color_test.3mf")
    ap.add_argument("-p", "--printer", default="Flashforge Creator 5 Pro 0.4 nozzle")
    ap.add_argument("-s", "--process", default="0.20mm Standard @FF C5")
    ap.add_argument("--only", type=int, default=None, metavar="HEAD",
                    help="print a single tile from this toolhead only "
                         "(1..N) -- the quickest check that a head engages")
    ap.add_argument("--colours", "--colors", dest="colours", metavar="HEX,HEX",
                    help="comma-separated colours actually loaded in heads "
                         "1..N (default %s). The send-print dialog matches "
                         "filaments to heads by colour, so a colour no head "
                         "carries silently lands back on head 1."
                         % ",".join(COLOURS))
    ap.add_argument("--profiles")
    a = ap.parse_args(argv)

    lib = B.find_library(a.profiles)
    machine = lib.flat("machine", a.printer)
    n = len(machine["nozzle_diameter"])
    bed_w, bed_h = B.bed_size(machine)

    if a.only is not None and not 1 <= a.only <= n:
        ap.error("--only must be 1..%d for this printer" % n)
    heads = [a.only] if a.only else list(range(1, n + 1))

    colours = [c.strip() for c in a.colours.split(",")] if a.colours else COLOURS
    if len(colours) < n:
        ap.error("--colours needs %d entries for this printer, got %d"
                 % (n, len(colours)))

    filaments = [{"type": "PLA", "colour": colours[i % len(colours)]}
                 for i in range(n)]
    cfg = B.build_config(lib, {}, a.printer, a.process, filaments, verbose=False,
                         shapes=B.load_shapes(), reference=B.load_reference())
    cfg["enable_prime_tower"] = "0"
    cfg["print_sequence"] = "by layer"
    cfg["curr_bed_type"] = "Textured PEI Plate"
    cfg["enable_support"] = "0"
    cfg["brim_type"] = "outer_only"
    cfg["brim_width"] = "3"

    app_tag = B.slicer_app_tag(lib)
    dst = Path(a.output)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES)
        z.writestr("_rels/.rels", RELS)
        z.writestr("3D/3dmodel.model",
                   build_model(n, bed_w, bed_h, app_tag, heads))
        z.writestr("Metadata/model_settings.config",
                   build_model_settings(n, heads))
        z.writestr("Metadata/project_settings.config",
                   json.dumps(cfg, indent=4, ensure_ascii=False))

    print("%s" % dst.resolve())
    print("  %d tile%s, %g x %g x %g mm each, from head%s %s"
          % (len(heads), "" if len(heads) == 1 else "s", TILE, TILE, HEIGHT,
             "" if len(heads) == 1 else "s",
             ", ".join(str(h) for h in heads)))
    print("  slots: %s" % ", ".join("%d=%s" % (i + 1, c)
                                    for i, c in enumerate(colours[:n])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
