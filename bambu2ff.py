#!/usr/bin/env python3
"""
bambu2ff -- convert a Bambu Studio AMS .3mf project into a Flashforge
Creator 5 / 5 Pro project that Orca-Flashforge (or Flash Studio) can open
and slice, with per-object and painted multi-colour assignments intact.

Mesh vertices and colour painting are preserved; placement transforms may
change when merging plates.
What gets replaced is the Bambu machine/process/filament configuration, which
is rebuilt from the Flashforge profiles that ship with Orca-Flashforge on this
machine -- so the values are the vendor's own, not guessed.
"""

import math
import posixpath
import tempfile
import argparse
import json
import os
import re
import sys
import zipfile
import io
import xml.etree.ElementTree as ET
from pathlib import Path

# ---------------------------------------------------------------- profiles

DEFAULT_PROFILE_ROOTS = [
    Path(os.environ.get("APPDATA", "")) / "Orca-Flashforge" / "system" / "Flashforge",
    Path(os.environ.get("APPDATA", "")) / "Flashforge" / "system" / "Flashforge",
    Path(os.environ.get("APPDATA", "")) / "FlashStudio" / "system" / "Flashforge",
]

# macOS stores user profiles in Application Support; packaged profiles may
# instead live inside the installed slicer's application bundle.
if sys.platform == "darwin":
    DEFAULT_PROFILE_ROOTS = [Path.home() / "Library/Application Support" / app / "system/Flashforge"
                             for app in ("Orca-Flashforge", "Flashforge", "FlashStudio")]
    for app in Path("/Applications").glob("*.app"):
        if any(name in app.name.lower() for name in ("flash", "orca")):
            DEFAULT_PROFILE_ROOTS.extend(app.glob("Contents/Resources/**/profiles/Flashforge"))


class ProfileLibrary:
    """Reads Orca-Flashforge's system profile JSONs and flattens `inherits`."""

    KINDS = ("machine", "process", "filament")

    def __init__(self, root):
        self.root = root
        self.index = {}          # (kind, name) -> path
        # Flashforge's own printer-specific filament profiles inherit from the
        # shared Orca library, which lives in a sibling vendor folder.
        shared = root.parent / "OrcaFilamentLibrary"
        roots = [root] + ([shared] if shared.is_dir() and shared != root else [])
        self.vendor_index = {}
        self.vendor_for_path = {}
        for base in roots:
            for kind in self.KINDS:
                directory = base / kind
                if directory.is_dir():
                    self._scan(directory, kind, base)

    def _scan(self, directory, kind, vendor):
        for p in sorted(directory.rglob("*.json")):
            try:
                name = json.loads(p.read_text(encoding="utf-8")).get("name")
            except (OSError, ValueError):
                continue
            if name:
                self.vendor_index[(vendor, kind, name)] = p
                self.vendor_for_path[p] = vendor
                self.index.setdefault((kind, name), p)

    def names(self, kind):
        return sorted(n for (k, n) in self.index if k == kind)

    def raw(self, kind, name):
        p = self.index.get((kind, name))
        if p is None:
            raise KeyError("no %s profile named %r under %s" % (kind, name, self.root))
        return json.loads(p.read_text(encoding="utf-8"))

    def flat(self, kind, name, _seen=None):
        """Resolve inheritance in the parent's vendor namespace, including base/."""
        path = self.index.get((kind, name))
        if path is None:
            raise KeyError("no %s profile named %r under %s" % (kind, name, self.root))
        def resolve(path, seen):
            if path in seen:
                raise ValueError("inherits cycle at %s" % path)
            data = json.loads(path.read_text(encoding="utf-8"))
            parent = data.get("inherits")
            base = {}
            if parent:
                vendor = self.vendor_for_path[path]
                shared = self.root.parent / "OrcaFilamentLibrary"
                parent_path = self.vendor_index.get((vendor, kind, parent))
                if parent_path is None:
                    parent_path = self.vendor_index.get((shared, kind, parent))
                if parent_path is None:
                    raise KeyError("Missing parent %r for %s" % (parent, path))
                base = resolve(parent_path, seen | {path})
            base.update(data)
            base.pop("inherits", None)
            return base
        return resolve(path, set())

    def processes_for(self, printer_profile_name):
        out = []
        for (kind, name), p in self.index.items():
            if kind != "process":
                continue
            d = json.loads(p.read_text(encoding="utf-8"))
            if printer_profile_name in (d.get("compatible_printers") or []):
                out.append(name)
        return sorted(out)


SHAPES_FILE = Path(__file__).resolve().parent / "orca_shapes.json"


def load_reference():
    """A project Flash Studio itself saved for this printer, used as the base
    template. Anything the Flashforge profiles do not define -- printer_extruder_id,
    filament_self_index, nozzle_volume_type and a few hundred others -- comes
    from here, so the converted project is structurally what the app expects."""
    try:
        return json.loads(SHAPES_FILE.read_text(encoding="utf-8")).get("defaults") or {}
    except Exception:
        return {}


def load_shapes():
    """Flash Studio's own view of which settings exist and how many entries
    each one has, learned by learn_shapes.py. Used instead of the Bambu file to
    decide a setting's shape -- the source project describes a different
    machine, so its shapes are wrong here (Bambu-only keys leak through, and
    scalars get written as arrays)."""
    try:
        return json.loads(SHAPES_FILE.read_text(encoding="utf-8"))["shapes"]
    except Exception:
        return {}


def find_library(explicit=None):
    roots = [Path(explicit)] if explicit else DEFAULT_PROFILE_ROOTS
    for r in roots:
        if (r / "machine").is_dir():
            lib = ProfileLibrary(r)
            if lib.index:
                return lib
    raise SystemExit(
        "Could not find Flashforge system profiles. Install Orca-Flashforge, "
        "or pass --profiles <dir containing machine/ process/ filament/>."
    )


# ---------------------------------------------------------------- 3mf input

SLICE_ARTIFACTS = re.compile(
    r"^Metadata/(top_\d+\.png|pick_\d+\.png|plate_no_light_\d+\.png"
    r"|slice_info\.config|_?plate_\d+\.gcode.*)$"
)


def read_bambu(path):
    z = zipfile.ZipFile(path)
    if "Metadata/project_settings.config" not in set(z.namelist()):
        z.close()
        raise SystemExit("%s: not a Bambu/Orca project .3mf "
                         "(no Metadata/project_settings.config)" % path.name)
    try:
        cfg = json.loads(z.read("Metadata/project_settings.config").decode("utf-8"))
    except Exception:
        z.close()
        raise
    return z, cfg


def used_extruders(z):
    """Filament slots referenced by object/part assignments."""
    used = set()
    try:
        ms = z.read("Metadata/model_settings.config").decode("utf-8", "replace")
    except KeyError:
        return used
    for m in re.finditer(r'key="extruder"\s+value="(\d+)"', ms):
        used.add(int(m.group(1)))
    return used


def has_painting(z):
    """Colour painting lives on the triangles, and Bambu keeps those in
    3D/Objects/*.model -- 3D/3dmodel.model is only the component index and
    never carries a paint_color. Checking just that file reported "no colour
    information" for projects whose colours were entirely painted."""
    for name in z.namelist():
        if name.startswith("3D/") and name.endswith(".model"):
            if b"paint_color" in z.read(name):
                return True
    return False


# ------------------------------------------------------------ config build

# Settings that express the author's intent and mean the same thing on any
# printer. Everything else comes from the Flashforge profile.
CARRY_OVER = [
    # layers / shells
    "layer_height", "initial_layer_print_height",
    "wall_loops", "top_shell_layers", "bottom_shell_layers",
    "top_shell_thickness", "bottom_shell_thickness",
    "top_surface_pattern", "bottom_surface_pattern",
    "internal_solid_infill_pattern",
    # infill
    "sparse_infill_density", "sparse_infill_pattern", "infill_direction",
    "infill_wall_overlap", "minimum_sparse_infill_area",
    # perimeters / quality
    "seam_position", "wall_sequence", "detect_thin_wall",
    "detect_overhang_wall", "ironing_type", "ironing_flow",
    "xy_hole_compensation", "xy_contour_compensation",
    "elefant_foot_compensation", "precise_outer_wall",
    # supports
    "enable_support", "support_type", "support_style",
    "support_threshold_angle", "support_on_build_plate_only",
    "support_top_z_distance", "support_bottom_z_distance",
    "support_base_pattern", "support_base_pattern_spacing",
    "support_interface_top_layers", "support_interface_bottom_layers",
    "support_interface_spacing", "support_object_xy_distance",
    "raft_layers", "raft_first_layer_density",
    # adhesion
    "brim_type", "brim_width", "brim_object_gap",
    "skirt_loops", "skirt_distance", "skirt_height",
    # plate-level
    "spiral_mode",
]
# NOT carried: print_sequence. Bambu projects are often saved "by object"
# because a single-nozzle AMS machine pays a purge penalty for every colour
# change. A Creator 5 Pro changes colour by swapping toolheads, so sequential
# printing buys nothing -- and on a spread-out plate the gantry drives into
# already-printed parts. The Flashforge profile's own value (by layer) is used
# instead; --sequential forces the old behaviour.

# Bambu/AMS-specific keys that must never survive into a Flashforge project.
DROP_PREFIXES = ("bbl_", "ams_", "bambu_")
SCRUB = {
    "compatible_printers", "compatible_printers_condition",
    "compatible_prints", "compatible_prints_condition",
    "inherits", "instantiation", "setting_id", "is_custom_defined",
    "different_settings_to_system", "inherits_group",
    "upward_compatible_machine", "print_compatible_printers",
    "extruder_ams_count", "physical_extruder_map",
    "extruder_max_nozzle_count", "extruder_nozzle_stats",
    "filament_extruder_compatibility", "filament_extruder_variant",
    "print_extruder_id", "print_extruder_variant",
    "printer_extruder_id", "printer_extruder_variant",
    "filament_ids",
    "default_filament_colour",
}

EXTRA_FILAMENT_VECTORS = {
    "filament_is_support": "0",
}

# How many toolheads a filament is allowed to print from. Bambu documents this
# as a bitmask, but observed behaviour says otherwise: with 3, a four-colour
# plate extruded from heads 1, 2 and 3 and refused only head 4 -- so 3 reads as
# a limit of three heads, not as bits 0+1. The value written below is
# (1 << heads) - 1, which is correct under either reading; an exact head count
# would be correct only under the limit reading.
# Both Bambu and the single-colour Flashforge reference project say 3, and on a
# four-head Creator 5 Pro that makes the GUI refuse head 4 with "The right
# nozzle can not print PLA" (Slic3r::GUI::PartPlate::check_filament_printable).
# The headless CLI never runs that check, so it slices clean either way.
FILAMENT_PRINTABLE = "filament_printable"

FF_FILAMENT_FOR_TYPE = {
    "PLA": "Flashforge Generic PLA",
    "PLA+": "Flashforge Generic PLA",
    "PLA-CF": "Flashforge Generic PLA-CF10",
    "PLA-Silk": "Flashforge Generic PLA-Silk",
    "Silk": "Flashforge Generic PLA-Silk",
    "PETG": "Flashforge Generic PETG",
    "PET": "Flashforge Generic PETG",
    "PETG-CF": "Flashforge Generic PETG-CF10",
    "ABS": "Flashforge Generic ABS",
    "ASA": "Flashforge Generic ASA",
    "TPU": "Flashforge Generic TPU",
    "PVA": "Flashforge Generic PVA",
    "HIPS": "Flashforge Generic HIPS",
}


PRINTER_TAGS = {
    "Flashforge Creator 5 Pro": "@FF C5P",
    "Flashforge Creator 5S Pro": "@FF C5P",
    "Flashforge Creator 5": "@FF C5",
    "Flashforge Creator 5S": "@FF C5",
}


def printer_tag(machine):
    return PRINTER_TAGS.get(machine.get("printer_model", ""))


def ff_filament_profile(lib, ftype, tag=None):
    """Prefer the profile written for this exact printer.

    Flash Studio's own projects use e.g. "Flashforge PLA Basic @FF C5P", not
    the generic profile -- the printer-specific one carries the per-head
    settings a toolchanger needs."""
    if tag and ftype:
        for want in ("Flashforge %s Basic %s" % (ftype, tag),
                     "Flashforge %s %s" % (ftype, tag),
                     "Generic %s %s" % (ftype, tag)):
            if ("filament", want) in lib.index:
                return want
        cands = [n for n in lib.names("filament")
                 if tag in n and "0.25" not in n
                 and re.search(re.escape(ftype), n, re.I)]
        if cands:
            return sorted(cands, key=len)[0]
    want = FF_FILAMENT_FOR_TYPE.get(ftype)
    if want and ("filament", want) in lib.index:
        return want
    for n in lib.names("filament"):
        if (n.startswith("Flashforge Generic") and "@" not in n
                and ftype and ftype.upper() in n.upper()):
            return n
    return "Flashforge Generic PLA"


def as_scalar(v):
    if isinstance(v, list):
        return v[0] if v else ""
    return v


FOUR_HEAD_SUFFIX = " 4H"


def four_head_preset(name):
    """The `<name> 4H` user preset if it is installed, else `name` unchanged.

    Those presets exist only to carry filament_printable = 15; see
    install_4head_presets.py for why the GUI needs it in a preset rather than
    in the project file."""
    base = Path(os.environ.get("APPDATA", "")) / "Orca-Flashforge" / "user"
    if not base.is_dir():
        return name
    for d in base.iterdir():
        if (d / "filament" / ("%s%s.json" % (name, FOUR_HEAD_SUFFIX))).is_file():
            return name + FOUR_HEAD_SUFFIX
    return name


def build_config(lib, bambu_cfg, machine_name, process_name, filaments, verbose,
                 keep_prime_tower=None, sequential=False, shapes=None,
                 reference=None):
    machine = lib.flat("machine", machine_name)
    process = lib.flat("process", process_name)

    out = dict(reference or {})  # a real Flash Studio project for this printer
    out.update(process)
    out.update(machine)          # machine wins on overlap

    # --- author intent carried across from the Bambu project
    carried = [k for k in CARRY_OVER if k in bambu_cfg]
    for k in carried:
        out[k] = bambu_cfg[k]

    # --- filaments: Flashforge generic profile per type, Bambu colour on top
    fil_profiles = []
    for f in filaments:
        name = ff_filament_profile(lib, f["type"], printer_tag(machine))
        fil_profiles.append((name, lib.flat("filament", name)))

    first = fil_profiles[0][1]
    n_fil = len(fil_profiles)
    n_src = len(bambu_cfg.get("filament_type") or [])

    # Orca validates that every per-filament (vector) setting has exactly as
    # many entries as there are filaments -- "filament_x's count 1 not equal to
    # filament_colour's size 4" -- so a vector setting the Flashforge profile
    # never mentions still has to be emitted, at full length. The Bambu project
    # supplies those defaults: any filament_* key it stores as a list whose
    # length equals its own filament count is a vector setting.
    # (Bambu 2.6 also stores nozzle-variant-doubled lists -- length 2 * n_src --
    # which Orca 2.3 does not understand; those are left out.)
    # Every key the filament profile defines is per-filament, not just the
    # ones prefixed "filament_" -- nozzle_temperature, pressure_advance, the
    # plate temperatures and the cooling fan settings all live here too, and
    # dropping them left the project missing hundreds of settings a real Flash
    # Studio project has.
    PROFILE_META = {"name", "from", "version", "instantiation", "setting_id",
                    "inherits", "is_custom_defined", "filament_id", "type"}
    fil_keys = set()
    for _, d in fil_profiles:
        fil_keys.update(k for k in d if k not in PROFILE_META)
    # Vector settings Orca requires but the Flashforge profiles never mention.
    # Missing ones default to length 1 and the slicer refuses the project with
    # "filament_x's count 1 not equal to filament_colour's size N".
    fil_keys |= set(EXTRA_FILAMENT_VECTORS)
    bambu_vec = {k for k, v in bambu_cfg.items()
                 if k.startswith("filament_") and isinstance(v, list)
                 and n_src and len(v) == n_src}
    fil_keys |= bambu_vec
    fil_keys -= SCRUB

    if shapes:
        # Anything Flash Studio has never heard of is Bambu-only; drop it.
        fil_keys &= set(shapes)
        scalar_keys = {k for k in fil_keys if shapes.get(k, n_fil) != n_fil}
    else:
        scalar_keys = {k for k in fil_keys if isinstance(first.get(k), str)}

    for k in sorted(fil_keys):
        if k in scalar_keys:
            # a genuine scalar setting; an array here is rejected with
            # "type must be string, but is array"
            if k in first:
                out[k] = str(as_scalar(first[k]))
            elif k in bambu_cfg:
                out[k] = str(as_scalar(bambu_cfg[k]))
            else:
                out[k] = str(EXTRA_FILAMENT_VECTORS.get(k, ""))
            continue
        vals = []
        for i, (_, d) in enumerate(fil_profiles):
            if k in d:
                vals.append(str(as_scalar(d[k])))
            elif k in bambu_vec:
                src = bambu_cfg[k]
                vals.append(str(src[i] if i < len(src) else src[0]))
            else:
                vals.append(str(as_scalar(
                    first.get(k, EXTRA_FILAMENT_VECTORS.get(k, "")))))
        out[k] = vals[:n_fil] + [vals[0]] * max(0, n_fil - len(vals))

    # Follows the *machine's* head count, not the project's filament count, and
    # never the reference project -- see FILAMENT_PRINTABLE above.
    n_heads = len(machine["nozzle_diameter"])
    out[FILAMENT_PRINTABLE] = [str((1 << n_heads) - 1)] * n_fil

    # Name the four-head user presets if install_4head_presets.py has put them
    # there. Flash Studio re-reads every per-filament setting from the preset
    # when it opens a project, so the filament_printable written above only
    # survives into the GUI if the *preset* carries it too.
    out["filament_settings_id"] = [four_head_preset(n) for n, _ in fil_profiles]
    out["filament_colour"] = [f["colour"] for f in filaments]
    out["filament_type"] = [f["type"] for f in filaments]

    # --- machine identity + per-extruder arrays sized to the real head count
    out["printer_model"] = machine["printer_model"]
    out["printer_variant"] = machine.get("printer_variant", "0.4")
    out["printer_settings_id"] = machine_name
    out["print_settings_id"] = process_name
    out["printer_technology"] = "FFF"
    for k in ("nozzle_diameter", "printable_area", "extruder_type",
              "extruder_offset", "extruder_colour", "extruder_variant_list",
              "default_nozzle_volume_type", "min_layer_height",
              "max_layer_height", "retraction_length", "retraction_speed",
              "deretraction_speed", "retract_length_toolchange",
              "extruder_printable_height", "long_retractions_when_cut"):
        if isinstance(machine.get(k), list):
            out[k] = list(machine[k])
    out["printable_height"] = machine["printable_height"]
    out["single_extruder_multi_material"] = machine.get(
        "single_extruder_multi_material", "0")

    # --- scrub anything Bambu-only that leaked through
    for k in list(out):
        if k.startswith(DROP_PREFIXES) or k in SCRUB:
            del out[k]

    # Retain the source/vendor tower choice unless the caller overrides it.
    # A toolchanger may still need priming; do not silently remove its tower.
    bed_notes = []
    # Build plate. Scrubbing this left the GUI defaulting to Smooth Coated PEI
    # and the wrong bed temperature.
    if str(machine.get("support_multi_bed_types", "0")) == "1":
        bed = bambu_cfg.get("curr_bed_type")
        if bed:
            # Only the plates the Flashforge filament profile has a temperature
            # for actually exist on this machine; Bambu-only plates (Supertack,
            # Cool Plate Plus...) would slice at a bed temp of 0.
            allowed = {"Cool Plate": "cool_plate_temp",
                       "Engineering Plate": "eng_plate_temp",
                       "High Temp Plate": "hot_plate_temp",
                       "Textured PEI Plate": "textured_plate_temp"}
            known = {b for b, k in allowed.items() if k in first}
            if bed not in known:
                bed_notes.append("bed type %r is Bambu-only -> Textured PEI Plate"
                                 % bed)
                bed = "Textured PEI Plate"
            out["curr_bed_type"] = bed

    # Use the target slicer's global mapping policy. The per-plate mapping
    # below must use the same automatic policy: forcing Manual can reject
    # valid PLA on extruder 3 with Flash Studio's own printable masks.
    for k in ("filament_map", "filament_map_mode"):
        if reference and k in reference:
            v = reference[k]
            out[k] = list(v)[:n_fil] if isinstance(v, list) else v

    if sequential:
        out["print_sequence"] = "by object"

    if keep_prime_tower is False:
        out["enable_prime_tower"] = "0"
        out["purge_in_prime_tower"] = "0"
    elif keep_prime_tower is True:
        out["enable_prime_tower"] = "1"
    elif "enable_prime_tower" in bambu_cfg:
        out["enable_prime_tower"] = str(as_scalar(bambu_cfg["enable_prime_tower"]))

    # Anything a real Flash Studio project carries that we still lack, take
    # from it verbatim -- printer_extruder_id in particular, which is how the
    # four addressable toolheads are declared. These were being scrubbed as
    # "Bambu keys"; they are not, they just need Flashforge values.
    if reference:
        restored = [k for k in reference if k not in out]
        for k in restored:
            v = reference[k]
            out[k] = list(v) if isinstance(v, list) else v
        if verbose and restored:
            print("  restored %d settings a real Flash Studio project carries"
                  % len(restored))

    # Final sweep: drop every setting Flash Studio does not recognise, and fix
    # the shape of any that survived at the wrong length.
    if shapes:
        unknown = [k for k in out
                   if k not in shapes and k not in ("version", "from", "name")]
        for k in unknown:
            del out[k]
        reshaped = []
        # A length of 1 does not say whether Flash Studio writes a bare string
        # or a one-element list -- both come back as one value. The reference
        # project settles it: keys it stores as ["x"] stay lists.
        one_elem_lists = {k for k, v in (reference or {}).items()
                          if isinstance(v, list) and len(v) == 1}
        for k, want in ((k, shapes[k]) for k in list(out) if k in shapes):
            v = out[k]
            if want == 1 and k in one_elem_lists:
                out[k] = v if isinstance(v, list) else [str(as_scalar(v))]
            elif want == 1 and isinstance(v, list):
                out[k] = str(as_scalar(v))
                reshaped.append(k)
            elif want == 0:
                out[k] = []
            elif want > 1 and isinstance(v, list) and len(v) != want:
                # Pad with the first entry, not the last. The machine limit
                # vectors are [normal, stealth, normal, normal, ...]: Flash
                # Studio's own projects repeat entry 0, so padding with the
                # last entry spread the stealth-mode limit across all six
                # remaining slots (20000 mm/s2 instead of 30000).
                pad = v[0] if v else ""
                out[k] = (list(v) + [pad] * want)[:want]
                reshaped.append(k)
        if verbose and (unknown or reshaped):
            print("  dropped %d settings Flash Studio does not know, reshaped %d"
                  % (len(unknown), len(reshaped)))

    out["version"] = str(as_scalar(machine.get("version", "2.3.0.0")))
    out["from"] = "project"
    out["name"] = "project_settings"

    for n in bed_notes:
        print("  fixed: %s" % n)
    if verbose:
        print("  carried %d intent settings from the Bambu project" % len(carried))
    return out


# --------------------------------------------------------------- rewriting

APP_RE = re.compile(rb'(<metadata name="Application">)[^<]*(</metadata>)')


def rewrite_model_app(data, app_tag):
    """Bambu stamps its own version here; Orca-Flashforge refuses to open a
    project whose stamped version is newer than itself."""
    new, n = APP_RE.subn(lambda m: m.group(1) + app_tag.encode() + m.group(2),
                         data, count=1)
    return new, n


def _srgb_to_lab(hex_colour):
    """Rough CIE L*a*b* for a #rrggbb string, D65. Good enough to rank which of
    four spools a fifth colour is closest to; plain RGB distance is not -- it
    calls light grey nearer to blue than to white."""
    try:
        h = hex_colour.lstrip("#")
        rgb = [int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
    except (ValueError, IndexError):
        return None
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
           for c in rgb]
    r, g, b = lin
    x = (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047
    y = (0.2126 * r + 0.7152 * g + 0.0722 * b)
    z = (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883
    f = [(t ** (1.0 / 3) if t > 0.008856 else 7.787 * t + 16.0 / 116)
         for t in (x, y, z)]
    return (116 * f[1] - 16, 500 * (f[0] - f[1]), 200 * (f[1] - f[2]))


def fold_slots(src_colours, n_ext):
    """Map every source filament slot (1-based) onto one of the n_ext toolheads.

    Slots 1..n_ext keep their own head. A machine with fewer heads than the
    project has colours has to put the extras somewhere, and the old rule --
    clamp to the last head -- is arbitrary: on a five-colour project the light
    grey landed on head 4 next to the blue. Fold onto the nearest surviving
    colour instead, so grey joins the white it is nearly indistinguishable
    from. Falls back to the clamp when a colour is missing or unparseable."""
    fold = {i: min(i, n_ext) for i in range(1, len(src_colours) + 1)}
    labs = [_srgb_to_lab(c) for c in src_colours[:n_ext]]
    for i in range(n_ext + 1, len(src_colours) + 1):
        want = _srgb_to_lab(src_colours[i - 1])
        cand = [(sum((a - b) ** 2 for a, b in zip(want, lab)), j + 1)
                for j, lab in enumerate(labs) if lab is not None]
        if want is not None and cand:
            fold[i] = min(cand)[1]
    return fold


def objects_by_name(text):
    """[(object id, name, [part names])] in file order."""
    out = []
    for oid, body in OBJECT_RE.findall(text):
        n = re.search(r'key="name"\s+value="([^"]*)"', body)
        parts = re.findall(r'<part\b[^>]*>\s*<metadata key="name"\s+value="([^"]*)"',
                           body)
        out.append((oid, n.group(1) if n else "", parts))
    return out


def match_object_heads(text, rules):
    """Assign toolheads by object/part name.

    Some projects carry no colour information at all -- every object sits on
    slot 1 because the author meant to split the colours by hand in the slicer
    and saved before doing it. There is nothing in the file to recover, so the
    assignment has to be stated: `--object-heads "saber=3,OKO=2"` puts every
    object whose own name or any part name contains "saber" on head 3, and so
    on. First matching rule wins; anything unmatched keeps head 1."""
    obj_head = {}
    for oid, name, parts in objects_by_name(text):
        hay = " | ".join([name] + parts).lower()
        for pat, head in rules:
            if pat.lower() in hay:
                obj_head[oid] = head
                break
    return obj_head


def apply_colour_stages(text, obj_head):
    """Rewrite every object's (and its parts') filament slot to the toolhead
    plate_colour_stages assigned it."""
    def sub(m):
        oid, body = m.group(1), m.group(2)
        head = obj_head.get(oid)
        if head is None:
            return m.group(0)
        body = re.sub(r'key="extruder"\s+value="\d+"',
                      'key="extruder" value="%d"' % head, body)
        if 'key="extruder"' not in body:
            body = ('\n    <metadata key="extruder" value="%d"/>' % head) + body
        return '<object id="%s">%s</object>' % (oid, body)

    return OBJECT_RE.sub(sub, text)


def rewrite_model_settings(text, n_ext, fold=None,
                           mapping_mode="Auto For Flush"):
    """Fold per-object filament indices onto real toolheads, and rewrite each
    plate's filament -> toolhead map.

    Bambu writes a per-plate `filament_maps` describing which of its one or two
    nozzles feeds each AMS slot -- typically "1 1 1 1 1". Copied verbatim onto a
    Creator 5 Pro that pins every colour to head 1, so the plate never uses the
    other three heads."""
    changed = [0]

    def sub(m):
        v = int(m.group(1))
        new = (fold or {}).get(v, min(v, n_ext))
        if new != v:
            changed[0] += 1
            v = new
        return 'key="extruder" value="%d"' % v

    text = re.sub(r'key="extruder"\s+value="(\d+)"', sub, text)

    maps = [0]

    def remap(m):
        maps[0] += 1
        return 'key="filament_maps" value="%s"' % " ".join(
            str(i + 1) for i in range(n_ext))

    text = re.sub(r'key="filament_maps"\s+value="[^"]*"', remap, text)
    text = re.sub(r'key="filament_volume_maps"\s+value="[^"]*"',
                  'key="filament_volume_maps" value="%s"' % " ".join(
                      "0" for _ in range(n_ext)), text)
    text = re.sub(r'key="filament_map_mode"\s+value="[^"]*"',
                  'key="filament_map_mode" value="%s"' % mapping_mode, text)
    return text, changed[0], maps[0]


def slicer_app_tag(lib):
    """Version string to stamp into the 3mf, taken from the installed slicer."""
    exe = Path("C:/Program Files/Flashforge/Flash Studio Desktop/flash studio.exe")
    ver = None
    for cand in (exe,):
        if cand.is_file():
            try:
                import subprocess
                out = subprocess.run([str(cand), "--help"], capture_output=True,
                                     text=True, timeout=60)
                m = re.search(r"Version\s+([\d.]+)", out.stdout + out.stderr)
                if m:
                    ver = m.group(1)
            except Exception:
                pass
    if not ver:
        ver = "2.3.2"
    parts = (ver.split(".") + ["0", "0", "0", "0"])[:4]
    return "Orca-Flashforge-" + ".".join("%02d" % int(x) for x in parts)


PLATE_RE = re.compile(r"<plate>.*?</plate>", re.S)
INSTANCE_RE = re.compile(r"<model_instance>.*?</model_instance>", re.S)


OBJECT_RE = re.compile(r'<object id="(\d+)">(.*?)</object>', re.S)


def plate_colour_stages(text, n_ext, stage_heads=None):
    """Work out which toolhead each object should print from, by treating every
    Bambu plate as a colour stage.

    An AMS machine has one nozzle and four slots, so a model needing more than
    four colours -- or one where a colour is only wanted on part of the model --
    gets split across plates and printed as separate jobs, with the operator
    swapping a spool between them. Slot 1 on the "eyes" plate and slot 1 on the
    "helmet" plate are different physical colours despite the same index.

    Merging those plates into one toolchanger job therefore cannot just copy the
    slot numbers: everything that was slot 1 would come out in one colour and
    the model would print monochrome. Each distinct (plate, slot) pair gets its
    own toolhead instead, which is exactly what the plates encoded.

    Returns (object id -> head, [(head, plate name, source slot)]) or
    (None, []) when the stages will not fit the machine's heads."""
    plates = PLATE_RE.findall(text)
    if len(plates) < 2:
        return None, []

    slot = {}
    for oid, body in OBJECT_RE.findall(text):
        m = re.search(r'key="extruder"\s+value="(\d+)"', body)
        slot[oid] = int(m.group(1)) if m else 1

    heads, stages, obj_head = {}, [], {}
    for pi, pl in enumerate(plates):
        pn = re.search(r'plater_name"\s+value="([^"]*)"', pl)
        pname = pn.group(1) if pn else "plate %d" % (pi + 1)
        for oid in re.findall(r'object_id"\s+value="(\d+)"', pl):
            key = (pi, slot.get(oid, 1))
            if key not in heads:
                if stage_heads:
                    # the operator knows which plates shared a spool; the file
                    # does not record it
                    if pi >= len(stage_heads):
                        return None, []
                    heads[key] = stage_heads[pi]
                else:
                    if len(heads) >= n_ext:
                        return None, []      # more stages than toolheads
                    heads[key] = len(heads) + 1
                stages.append((heads[key], pname, slot.get(oid, 1)))
            obj_head[oid] = heads[key]
    if len(stages) < 2:
        return None, []
    return obj_head, stages


def merge_plates(text):
    """Fold every Bambu plate onto one Flashforge plate.

    A Bambu AMS machine feeds one nozzle, so a model whose parts each need a
    different colour is often split across plates and printed as separate jobs.
    A Creator 5 Pro swaps toolheads mid-layer, so all of it belongs on one
    plate in one job."""
    plates = PLATE_RE.findall(text)
    if len(plates) < 2:
        return text, 0, []

    instances = []
    for pl in plates:
        instances.extend(INSTANCE_RE.findall(pl))

    body = INSTANCE_RE.sub("", plates[0])
    joined = "".join("\n    " + i for i in instances)
    body = body.replace("</plate>", joined + "\n  </plate>")

    out = text.replace(plates[0], "@@KEEP@@")
    for pl in plates[1:]:
        out = out.replace(pl, "")
    out = out.replace("@@KEEP@@", body)
    out = re.sub(r"\n\s*\n+", "\n", out)
    return out, len(plates), instances


def object_offsets(model_xml):
    """World XY of each build item, so plate-grid offsets can be measured."""
    pos = {}
    for m in re.finditer(r'<item[^>]*objectid="(\d+)"[^>]*transform="([^"]*)"', model_xml):
        t = m.group(2).split()
        if len(t) == 12:
            pos[m.group(1)] = (float(t[9]), float(t[10]))
    return pos


# ------------------------------------------------------------- arrangement

MODEL_NS = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"


def _part_bboxes(z, path):
    """min/max x,y per object id inside one 3mf part file."""
    out = {}
    cur = None
    data = z.read(path.lstrip("/"))
    for ev, el in ET.iterparse(io.BytesIO(data), events=("start", "end")):
        if ev == "start" and el.tag == MODEL_NS + "object":
            cur = el.get("id")
            out[cur] = [1e18, 1e18, -1e18, -1e18]
        elif ev == "end" and el.tag == MODEL_NS + "vertex" and cur:
            x, y = float(el.get("x")), float(el.get("y"))
            b = out[cur]
            b[0] = min(b[0], x); b[1] = min(b[1], y)
            b[2] = max(b[2], x); b[3] = max(b[3], y)
            el.clear()
        elif ev == "end" and el.tag == MODEL_NS + "object":
            el.clear()
    return out


def _apply(t, x, y):
    """XY of (x,y) under a 3mf row-major 4x3 transform string."""
    return (t[0] * x + t[3] * y + t[9], t[1] * x + t[4] * y + t[10])


IDENTITY = [1., 0., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0.]


def _transform(value):
    t = [float(v) for v in value.split()] if value else list(IDENTITY)
    if len(t) != 12 or not all(math.isfinite(v) for v in t):
        raise ValueError("Invalid 3MF transform")
    return t


def _box3_under(t, b):
    points = [(t[0]*x+t[3]*y+t[6]*z+t[9],
               t[1]*x+t[4]*y+t[7]*z+t[10],
               t[2]*x+t[5]*y+t[8]*z+t[11])
              for x in (b[0], b[3]) for y in (b[1], b[4]) for z in (b[2], b[5])]
    return [min(p[i] for p in points) for i in range(3)] + [max(p[i] for p in points) for i in range(3)]


def _bbox_under(t, b):
    if len(b) == 4:
        b = [b[0], b[1], 0, b[2], b[3], 0]
    r = _box3_under(t, b)
    return [r[0], r[1], r[3], r[4]]


def object_footprints(z, model_xml):
    """Conservative XYZ bounds for inline meshes and nested components."""
    root_path = "3D/3dmodel.model"
    docs = {root_path: ET.fromstring(model_xml)}
    cache = {}
    def bounds(path, oid, active):
        key = (path, oid)
        if key in active:
            raise ValueError("Cyclic 3MF component graph")
        if key in cache:
            return cache[key]
        if path not in docs:
            docs[path] = ET.fromstring(z.read(path))
        doc = docs[path]
        if doc.get("unit", "millimeter") != "millimeter":
            raise ValueError("Plate merging requires millimeter model units")
        obj = next((o for o in doc.findall(MODEL_NS+'resources/'+MODEL_NS+'object')
                    if o.get('id') == oid), None)
        if obj is None:
            raise ValueError("Missing 3MF component %s:%s" % key)
        boxes = []
        vertices = obj.findall(MODEL_NS+'mesh/'+MODEL_NS+'vertices/'+MODEL_NS+'vertex')
        if vertices:
            pts = [tuple(float(v.get(k)) for k in ('x','y','z')) for v in vertices]
            if not all(math.isfinite(n) for v in pts for n in v):
                raise ValueError("Non-finite mesh vertex")
            boxes.append([min(v[i] for v in pts) for i in range(3)] +
                         [max(v[i] for v in pts) for i in range(3)])
        for comp in obj.findall(MODEL_NS+'components/'+MODEL_NS+'component'):
            ref = next((v for k,v in comp.attrib.items() if k.rsplit('}',1)[-1]=='path'), '')
            target = path if not ref else (ref.lstrip('/') if ref.startswith('/') else
                     posixpath.normpath(posixpath.join(posixpath.dirname(path),ref)))
            boxes.append(_box3_under(_transform(comp.get('transform')),
                         bounds(target, comp.get('objectid'), active | {key})))
        if not boxes:
            raise ValueError("Object %s has no measurable geometry" % oid)
        box = [min(b[i] for b in boxes) for i in range(3)] + [max(b[i] for b in boxes) for i in range(3,6)]
        cache[key] = box
        return box
    return {o.get('id'): bounds(root_path, o.get('id'), set())
            for o in docs[root_path].findall(MODEL_NS+'resources/'+MODEL_NS+'object')}


def arrange_items(model_xml, foot, bed_w, bed_h, gap=8.0, margin=6.0):
    """Shelf-pack every build item onto one bed, centred.

    Bambu spreads multi-plate projects across a grid of virtual beds, so after
    merging the plates every object still sits at its old grid offset, far
    outside the Flashforge's 256 mm bed."""
    root = ET.fromstring(model_xml)
    items = root.findall(MODEL_NS+'build/'+MODEL_NS+'item')
    matches = list(re.finditer(r'<(?:[\w]+:)?item\b[^>]*>', model_xml))
    if not items or len(items) != len(matches):
        raise ValueError("Cannot identify all build items for plate merging")
    boxes = []
    for item, m in zip(items, matches):
        t = _transform(item.get('transform'))
        b = foot.get(item.get('objectid'))
        if not b:
            raise ValueError("Missing footprint for build item " + str(item.get('objectid')))
        r = _bbox_under(t[:9] + [0.0, 0.0, 0.0], b)
        boxes.append((m, t, r, r[2] - r[0], r[3] - r[1]))

    avail_w = bed_w - 2 * margin
    order = sorted(range(len(boxes)), key=lambda i: -boxes[i][4])
    rows, cur, cur_w, cur_h = [], [], 0.0, 0.0
    for i in order:
        w, h = boxes[i][3], boxes[i][4]
        add = w if not cur else cur_w + gap + w
        if cur and add > avail_w:
            rows.append((cur, cur_w, cur_h))
            cur, cur_w, cur_h = [], 0.0, 0.0
            add = w
        cur.append(i); cur_w = add; cur_h = max(cur_h, h)
    if cur:
        rows.append((cur, cur_w, cur_h))

    total_h = sum(r[2] for r in rows) + gap * (len(rows) - 1)
    if total_h > bed_h - 2 * margin or any(r[1] > avail_w for r in rows):
        raise ValueError("Objects do not fit one %gx%g mm bed; use --keep-plates" % (bed_w, bed_h))

    y = (bed_h - total_h) / 2.0
    placed = {}
    for idxs, row_w, row_h in rows:
        x = (bed_w - row_w) / 2.0
        for i in idxs:
            placed[i] = (x + boxes[i][3] / 2.0, y + row_h / 2.0)
            x += boxes[i][3] + gap
        y += row_h + gap

    out, last = [], 0
    for i, (m, t, r, w, h) in enumerate(boxes):
        cx, cy = placed[i]
        t = list(t)
        t[9] = cx - (r[0] + r[2]) / 2.0
        t[10] = cy - (r[1] + r[3]) / 2.0
        out.append(model_xml[last:m.start()])
        value = " ".join(("%.6f" % v).rstrip("0").rstrip(".") or "0" for v in t)
        tag = m.group(0)
        if re.search(r"\btransform\s*=", tag):
            tag = re.sub(r"\btransform\s*=\s*([\"']).*?\1", lambda _: 'transform="'+value+'"', tag)
        else:
            tag = re.sub(r"/?>$", lambda end: ' transform="'+value+'"'+end.group(0), tag)
        out.append(tag)
        last = m.end()
    out.append(model_xml[last:])
    return "".join(out), len(boxes), []


def bed_size(machine):
    pts = [p.split("x") for p in machine["printable_area"]]
    xs = [float(a) for a, _ in pts]
    ys = [float(b) for _, b in pts]
    return max(xs) - min(xs), max(ys) - min(ys)


def resolve_conflicts(z, cfg, out, drop_variable_layers):
    """Orca rejects combinations Bambu Studio allows. Fix them here rather than
    handing the user a slicer error."""
    notes = []
    names = z.namelist()
    lhp = next((n for n in names if n.endswith("layer_heights_profile.txt")), None)
    var_layers = bool(lhp) and z.getinfo(lhp).file_size > 2

    # Bambu stores a variable layer height profile per object, and happily
    # leaves it off some of them. Orca refuses that when printing by object:
    # "all objects don't have the same variable layer height".
    partial = False
    if var_layers:
        prof_ids = set(re.findall(r"object_id=(\d+)",
                                  z.read(lhp).decode("utf-8", "replace")))
        try:
            ms = z.read("Metadata/model_settings.config").decode("utf-8", "replace")
            all_ids = set(re.findall(r'<object id="(\d+)"', ms))
        except KeyError:
            all_ids = prof_ids
        # A profile on some objects but not others makes Flash Studio complain
        # that "all objects don't have the same variable layer height",
        # whichever print sequence is in use.
        partial = bool(all_ids) and prof_ids != all_ids

    organic = (str(out.get("enable_support", "0")) == "1"
               and (out.get("support_style") in ("default", "organic"))
               and "tree" in str(out.get("support_type", "")))

    strip = False
    if var_layers and (drop_variable_layers or partial):
        strip = True
        if partial and not drop_variable_layers:
            notes.append("variable layer height dropped: only %d of %d objects "
                         "carried a profile, which Flash Studio rejects"
                         % (len(prof_ids), len(all_ids)))
        else:
            notes.append("variable layer height dropped (--drop-variable-layers)")
    elif var_layers and organic:
        out["support_style"] = "tree_slim"
        notes.append("support style organic -> tree_slim (Orca cannot combine "
                     "organic supports with variable layer height; use "
                     "--drop-variable-layers to keep organic instead)")
    return notes, strip


def convert(src, dst, lib, machine_name, process_name, verbose=True,
            drop_variable_layers=False, keep_prime_tower=None,
            sequential=False, merge=True, stage_heads=None,
            object_heads=None):
    src, dst = Path(src), Path(dst)
    if src.resolve() == dst.resolve() or (dst.exists() and os.path.samefile(src, dst)):
        raise ValueError("Input and output must be different files")
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".bambu2ff-", suffix=".3mf", dir=dst.parent)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        z, cfg = read_bambu(src)
        with z:
            _convert_open(z, cfg, tmp, lib, machine_name, process_name, verbose,
                          drop_variable_layers, keep_prime_tower, sequential,
                          merge, stage_heads, object_heads)
        with zipfile.ZipFile(tmp) as check:
            if check.testzip() is not None:
                raise ValueError("Output archive failed CRC validation")
        os.replace(tmp, dst)
        return dst
    finally:
        tmp.unlink(missing_ok=True)


def _convert_open(z, cfg, dst, lib, machine_name, process_name, verbose=True,
            drop_variable_layers=False, keep_prime_tower=None,
            sequential=False, merge=True, stage_heads=None,
            object_heads=None):
    machine = lib.flat("machine", machine_name)
    n_ext = len(machine["nozzle_diameter"])

    src_types = cfg.get("filament_type") or ["PLA"]
    src_cols = cfg.get("filament_colour") or []
    n_src = len(src_types)

    filaments = []
    for i in range(min(n_src, n_ext)):
        col = src_cols[i] if i < len(src_cols) and src_cols[i] else "#FFFFFF"
        filaments.append({"type": src_types[i], "colour": col})
    while len(filaments) < n_ext:
        filaments.append({"type": filaments[0]["type"], "colour": "#FFFFFF"})

    used = used_extruders(z)
    painted = has_painting(z)

    print("  source : %s / %d filaments %s"
          % (cfg.get("printer_model", "?"), n_src, src_cols[:n_src]))
    print("  target : %s / %d toolheads" % (machine_name, n_ext))
    fold = fold_slots(src_cols[:n_src], n_ext)
    if n_src > n_ext:
        print("  ! %d filament slots -> %d. Extra slots fold onto the nearest "
              "surviving colour:" % (n_src, n_ext))
        for i in range(n_ext + 1, n_src + 1):
            print("      slot %d %s -> slot %d %s"
                  % (i, src_cols[i - 1] if i <= len(src_cols) else "?",
                     fold[i], src_cols[fold[i] - 1]
                     if fold[i] <= len(src_cols) else "?"))
    if painted:
        print("  colour painting present: preserved byte-for-byte "
              "(Orca-Flashforge reads the same paint format)")
    if used:
        print("  object-level filament slots in use: %s" % sorted(used))

    new_cfg = build_config(lib, cfg, machine_name, process_name, filaments, verbose,
                           keep_prime_tower=keep_prime_tower,
                           sequential=sequential, shapes=load_shapes(),
                           reference=load_reference())
    app_tag = slicer_app_tag(lib)
    notes, strip_layers = resolve_conflicts(z, cfg, new_cfg, drop_variable_layers)
    for n in notes:
        print("  fixed: %s" % n)

    merged_plates = 0
    if merge:
        try:
            ms = z.read("Metadata/model_settings.config").decode("utf-8", "replace")
            merged_plates = len(PLATE_RE.findall(ms))
            merged_plates = merged_plates if merged_plates > 1 else 0
        except KeyError:
            pass

    if merged_plates and "3D/3dmodel.model" not in z.namelist():
        raise ValueError("Cannot merge plates without the build model")
    dst.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as out:
        for item in z.infolist():
            name = item.filename
            if SLICE_ARTIFACTS.match(name):
                continue                      # stale Bambu slice results
            if strip_layers and name.endswith("layer_heights_profile.txt"):
                continue
            if merge and re.match(r"^Metadata/plate_(?!1\b)\d+\.(json|png)$", name):
                continue                      # extra plates are gone
            if name == "Metadata/project_settings.config":
                out.writestr(name, json.dumps(new_cfg, indent=4, ensure_ascii=False))
                continue
            data = z.read(name)
            if name == "3D/3dmodel.model":
                data, n = rewrite_model_app(data, app_tag)
                if n:
                    print("  stamped slicer version as %s" % app_tag)
                if merge and merged_plates:
                    xml = data.decode("utf-8", "replace")
                    foot = object_footprints(z, xml)
                    bed_w, bed_h = bed_size(machine)
                    xml, moved, warn = arrange_items(xml, foot, bed_w, bed_h)
                    for w in warn:
                        print("  ! %s" % w)
                    if moved:
                        print("  arranged %d objects on one %gx%g mm bed"
                              % (moved, bed_w, bed_h))
                    data = xml.encode("utf-8")
            elif name == "Metadata/model_settings.config":
                text = data.decode("utf-8", "replace")
                if object_heads:
                    named = match_object_heads(text, object_heads)
                    if named:
                        print("  assigning toolheads by object name:")
                        for oid, nm, parts in objects_by_name(text):
                            if oid in named:
                                print("      head %d  <- %s"
                                      % (named[oid], nm or parts[0] if parts
                                         else oid))
                    else:
                        print("  ! --object-heads matched nothing")
                if merge:
                    obj_head, stages = plate_colour_stages(
                        text, n_ext, stage_heads)
                    text, n_plates, insts = merge_plates(text)
                    if n_plates:
                        print("  merged %d Bambu plates into one plate "
                              "(%d objects) -- a toolchanger prints them in a "
                              "single job" % (n_plates, len(insts)))
                    if object_heads:
                        obj_head, stages = named, []
                    if obj_head:
                        text = apply_colour_stages(text, obj_head)
                        if stages:
                            print("  each Bambu plate was a colour stage (a "
                                  "spool swap between jobs), so each gets its "
                                  "own head:")
                        for head, pname, src in stages:
                            print("      head %d  <- plate %-20s (was slot %d)"
                                  % (head, '"%s"' % pname, src))
                        if stages:
                            print("    load the spools to match, or the "
                                  "colours will not land where the plates "
                                  "intended")
                    elif n_plates > 1:
                        print("  ! %d plates merged but their colour stages do "
                              "not fit %d heads; slot numbers kept as-is"
                              % (n_plates, n_ext))
                text, clamped, maps = rewrite_model_settings(
                    text, n_ext, fold,
                    str(new_cfg.get("filament_map_mode", "Auto For Flush")))
                if clamped:
                    print("  folded %d object/part filament assignment(s) onto "
                          "a surviving slot" % clamped)
                if maps:
                    print("  remapped %d plate filament map(s) to one colour per "
                          "toolhead (1..%d)" % (maps, n_ext))
                data = text.encode("utf-8")
            elif re.match(r"^Metadata/plate_\d+\.json$", name):
                try:
                    p = json.loads(data.decode("utf-8"))
                    p["first_extruder"] = -1
                    p["filament_ids"] = []
                    p["filament_colors"] = []
                    p["nozzle_diameter"] = float(new_cfg["nozzle_diameter"][0])
                    data = json.dumps(p, ensure_ascii=False).encode("utf-8")
                except Exception:
                    pass
            out.writestr(item, data)
    return dst


# -------------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="bambu2ff",
        description="Convert a Bambu Studio AMS .3mf project for a Flashforge "
                    "Creator 5 / 5 Pro (4 toolheads).")
    ap.add_argument("input", nargs="*", help="Bambu .3mf project file(s)")
    ap.add_argument("-o", "--output",
                    help="output .3mf (single input) or output directory")
    ap.add_argument("-p", "--printer", default="Flashforge Creator 5 Pro 0.4 nozzle",
                    help="target machine profile name")
    ap.add_argument("-s", "--process", default=None,
                    help="target process profile name "
                         "(default: closest layer height to the source)")
    ap.add_argument("--profiles", help="directory holding machine/ process/ filament/")
    ap.add_argument("--drop-variable-layers", action="store_true",
                    help="on the organic-supports conflict, drop the variable "
                         "layer height profile instead of changing support style")
    tower = ap.add_mutually_exclusive_group()
    tower.add_argument("--keep-prime-tower", dest="keep_prime_tower", action="store_true",
                       help="enable the prime tower")
    tower.add_argument("--no-prime-tower", dest="keep_prime_tower", action="store_false",
                       help="explicitly disable the prime tower")
    ap.set_defaults(keep_prime_tower=None)
    ap.add_argument("--sequential", action="store_true",
                    help="print one object at a time (off by default: pointless "
                         "on a toolchanger and a collision risk)")
    ap.add_argument("--keep-plates", action="store_true",
                    help="keep the Bambu plate split instead of merging every "
                         "plate onto one (merging is the default: a toolchanger "
                         "prints all the colours in one job)")
    ap.add_argument("--stage-heads", metavar="H,H,...",
                    help="toolhead for each Bambu plate, in plate order, e.g. "
                         "1,3,2,1 when plates 1 and 4 were printed with the "
                         "same spool. By default every plate becomes its own "
                         "head; nothing in the file records which plates shared "
                         "a colour, so this is the only way to say so.")
    ap.add_argument("--object-heads", metavar="NAME=H,NAME=H",
                    help="assign toolheads by object or part name, e.g. "
                         "\"stl_1=3,OKO=2\". For projects that carry no colour "
                         "assignment at all -- everything on slot 1 because the "
                         "author meant to split it by hand. First match wins.")
    ap.add_argument("--list", action="store_true",
                    help="list available Flashforge printers and processes, then exit")
    a = ap.parse_args(argv)

    object_heads = None
    if a.object_heads:
        object_heads = []
        for item in a.object_heads.split(","):
            if "=" not in item:
                ap.error("--object-heads wants NAME=HEAD pairs")
            pat, _, head = item.rpartition("=")
            try:
                object_heads.append((pat.strip(), int(head)))
            except ValueError:
                ap.error("--object-heads: %r is not a head number" % head)

    stage_heads = None
    if a.stage_heads:
        try:
            stage_heads = [int(x) for x in a.stage_heads.split(",")]
        except ValueError:
            ap.error("--stage-heads takes comma-separated head numbers")

    lib = find_library(a.profiles)

    if a.list:
        print("profiles: %s\n" % lib.root)
        print("printers:")
        for n in lib.names("machine"):
            if "Creator 5" in n:
                print("  ", n)
        print("\nprocesses for %r:" % a.printer)
        for n in lib.processes_for(a.printer):
            print("  ", n)
        return 0

    if not a.input:
        ap.error("give at least one input .3mf (or --list)")

    if ("machine", a.printer) not in lib.index:
        print("unknown printer profile %r. Try --list." % a.printer, file=sys.stderr)
        return 2

    procs = lib.processes_for(a.printer)
    if not procs:
        print("no process profiles are compatible with %r" % a.printer, file=sys.stderr)
        return 2

    rc = 0
    multi = len(a.input) > 1
    for raw in a.input:
        src = Path(raw)
        if not src.is_file():
            print("!! %s: not found" % src, file=sys.stderr)
            rc = 1
            continue

        process = a.process
        if process is None:
            try:
                _, cfg = read_bambu(src)
                lh = float(as_scalar(cfg.get("layer_height", 0.2)))
            except Exception:
                lh = 0.2

            def dist(n, _lh=lh):
                m = re.match(r"([\d.]+)mm", n)
                return abs(float(m.group(1)) - _lh) if m else 9.0

            process = min(procs, key=dist)
        if ("process", process) not in lib.index:
            print("!! unknown process profile %r" % process, file=sys.stderr)
            rc = 1
            continue

        if a.output and not multi and not Path(a.output).is_dir():
            dst = Path(a.output)
        else:
            outdir = Path(a.output) if a.output else src.parent
            dst = outdir / (src.stem + "_FF_Creator5Pro.3mf")

        print("\n%s" % src.name)
        print("  process: %s" % process)
        convert(src, dst, lib, a.printer, process,
                drop_variable_layers=a.drop_variable_layers,
                keep_prime_tower=a.keep_prime_tower,
                sequential=a.sequential,
                merge=not a.keep_plates,
                stage_heads=stage_heads,
                object_heads=object_heads)
        print("  -> %s" % dst)
    return rc


if __name__ == "__main__":
    sys.exit(main())
