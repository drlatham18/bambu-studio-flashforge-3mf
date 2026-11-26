# Setting up on a new machine

Everything the converter needs is either in this repo or learned from a local
Flash Studio install. No third-party Python packages — stdlib only, 3.8+.

## 1. Install Flash Studio

Flash Studio Desktop (or Orca-Flashforge). The converter reads its bundled
Flashforge profiles; without them it exits with *"Could not find Flashforge
system profiles."*

Profiles are looked for, in order:

```
%APPDATA%\Orca-Flashforge\system\Flashforge
%APPDATA%\Flashforge\system\Flashforge
%APPDATA%\FlashStudio\system\Flashforge
```

Elsewhere: `--profiles <dir containing machine/ process/ filament/>`.

The slicer executable is hardcoded in two places for headless verification:

```
C:/Program Files/Flashforge/Flash Studio Desktop/flash studio.exe
```

`bambu2ff.py:708` and `learn_shapes.py:31`. Edit both if it installs elsewhere.

## 2. Install the 4-head filament presets — REQUIRED

```
python install_4head_presets.py
```

Without this, **heads 3 and 4 cannot be used.** Stock Flash Studio defaults
`filament_printable` to `3` (a two-nozzle default inherited from Bambu and
never raised), so loading a project that assigns anything to head 4 fails in
the GUI with *"The right nozzle can not print PLA."* Patching the `.3mf` does
not help — Flash Studio re-reads every per-filament setting from the preset
when it opens a project.

The script writes one user preset per compatible system preset into
`%APPDATA%\Orca-Flashforge\user\*\filament\`, named `<preset> 4H`, inheriting
everything and overriding only `filament_printable = 15`. 49 presets on the
reference install. `--uninstall` removes them.

Full derivation, including the disassembly of the check in
`Orca-Flashforge.dll`, is in `NOTES.md` §1.

## 3. Re-learn setting shapes if the Flash Studio version differs

`orca_shapes.json` is committed and holds two things: `shapes` (641 settings
and how many entries each takes, 43 of them per-filament) and `defaults` (the
base template, taken from a project Flash Studio itself saved). Both were
learned against **Flash Studio 1.7.15 / Orca-Flashforge 2.3.2**.

On a different version:

```
python learn_shapes.py
```

It builds a project from Flashforge profiles alone, slices it headlessly, and
reads the `CONFIG_BLOCK` the slicer writes into the G-code. Anything absent
from that list is treated as Bambu-only and dropped by the converter.

## 4. Prove the machine side

```
python maketest.py
```

Writes `C5Pro_4color_test.3mf` — four 18 mm tiles, 2.4 mm tall, one per
toolhead, ~7 minutes and ~3 g. It exercises every toolchange a real job needs.
`--only N` for a single head. `--colours` to override; it defaults to the
spools loaded on the reference machine (`#1B1B1B, #FFFFFF, #F82D29, #F9903B`).

**The colours matter.** The send-print dialog maps sliced filaments to heads
**by colour**, against what the printer reports as loaded; a colour no head is
carrying silently falls back to head 1. Set `--colours` to what is actually on
the machine or the test will look like the head-4 bug all over again
(`NOTES.md` §3).

## 5. Convert

```
python bambu2ff.py "model.3mf"
python bambu2ff.py --list
```

Output lands beside the input as `<name>_FF_Creator5Pro.3mf`.

## Verifying a conversion

Slice headlessly, then open in the GUI anyway — the CLI does not raise every
error the GUI does, and the nozzle-compatibility message appears only on GUI
load.

```
"C:\Program Files\Flashforge\Flash Studio Desktop\flash studio.exe" --slice 0 --outputdir out converted.3mf
```

Zero unknown keys and zero shape mismatches against a pure-Flashforge config
block is the pass condition.

## Example projects

Not in the repo. `*.3mf` is gitignored, and the two real test projects
referenced in `NOTES.md` are third-party models:

| file | what it exercises | flags needed |
|---|---|---|
| `1plate_3color_parts_AMS.3mf` | painted triangles, disjoint shells, unpainted fallback | none |
| `4_plates_Colored_AMS.3mf` | multi-plate colour stages merged to one plate | `--stage-heads 1,3,2,1` |

`maketest.py` generates a self-contained example from scratch, which is the one
to start with on a new machine.

## Read the notes

`NOTES.md` is the findings log from the session that made head 4 work. Read §4
before concluding a project has no colour data — colour lives in the painted
triangles under `3D/Objects/*.model`, not in `3D/3dmodel.model`, and believing
otherwise sends you inventing per-object assignments you do not need.
