# Findings — 2026-08-31

Everything below was established live against the real machine, the real
Flash Studio install, and real project files. Where something is inferred
rather than observed, it says so.

State at the end of the day: **a Vader print is on the bed, ~20% in, all three
colours landing correctly.** That is the first fully working conversion.

---

## 1. The head-4 blocker: `filament_printable`

**Symptom.** Loading a project with anything assigned to head 4 gave
*"The right nozzle can not print PLA."* in the GUI and refused to slice.
The headless CLI sliced the same file cleanly.

**The actual check**, disassembled from `Orca-Flashforge.dll` (found by locating
the string `The %s nozzle can not print %s.` at file offset `0x680c348` and
following its only code xref at `0x29be2eb`):

```
; gate
call    <plate filament_map_mode>
cmp     eax, 3            ; 3 = "Default" -> fall through to the global config
jne     skip
  ... read "filament_map_mode" from the print config ...
skip:
cmp     ebx, 2            ; 2 = Manual
je      run_check
mov     al, 1
ret                       ; any other mode passes unconditionally

; per filament used on the plate
edx = filament_printable[i]
ecx = filament_map[i] - 1        ; 0-based nozzle
sar edx, cl
test dl, 1
jne  next                        ; bit set -> allowed
test ecx, ecx
jne  "right"                     ; nozzle != 0
lea  "left"                      ; nozzle == 0
```

So it is a plain bitmask, `printable >> (map - 1) & 1`. "left"/"right" is only
`nozzle == 0` vs `nozzle != 0` — on a four-head machine "right nozzle" means
"any head other than head 1", not head 2.

Mode enum, from the string table at `0x67843e0`:
`0 Auto For Flush`, `1 Auto For Match`, `2 Manual`, `3 Default`.
**The check only runs in Manual mode.**

**Where 3 comes from.** No Flashforge profile defines `filament_printable`
anywhere in the installation:

```
grep -rl filament_printable %APPDATA%/Orca-Flashforge/     -> nothing
grep -rl filament_printable ".../resources/profiles/"      -> 5 files, all
    Bambu dual-nozzle H2D TPU presets (value 1 or 2 = one nozzle only)
```

It therefore falls back to the built-in default **3** — a two-nozzle default
Flashforge inherited from Bambu and never raised. The GUI string
*"Manually assign filament to the left or right nozzle"* (`0x6911b40`) is the
same oversight. **Stock Flash Studio cannot use head 3 or 4 in Manual mode.**

**Why fixing the .3mf did not work.** Flash Studio re-reads every per-filament
setting from the filament preset when it opens a project. Proven by comparing a
generated file against Flash Studio's own save of it: `filament_printable`
15 → 3, `filament_diameter` 2.85 → 1.75, `nozzle_temperature_initial_layer`
205 → 220, `hot_plate_temp` 60 → 55, preset name swapped to `Generic PLA @FF C5P`.
Nothing written into the project survived.

**The fix.** `install_4head_presets.py` writes one user preset per compatible
system preset into `%APPDATA%/Orca-Flashforge/user/*/filament/`, named
`<preset> 4H`, inheriting everything and overriding only
`filament_printable = 15`. 49 presets installed. The converter names those
presets when they are present (`four_head_preset()` in `bambu2ff.py`).

Confirmed working in the GUI the same day: no error, head 4 engaged for the
first time. `--uninstall` removes them.

---

## 2. Three separate bugs stood between us and head 4

In the order they had to fall:

1. **Plate `filament_maps`** — Bambu writes `1 1 1 1 1`, pinning every colour to
   head 1. Rewritten to `1 2 3 4`. (Fixed 2026-08-30.)
2. **Project-level `filament_map`** — was still being copied from the reference
   project, a single-colour Benchy, so it said `1,1,1,1` even while the plate
   said `1 2 3 4`. The GUI showed the whole plate on head 1 until overridden by
   hand. Now written as `1..n` with mode `Manual`.
3. **`filament_printable`** — section 1 above.

---

## 3. The send-print dialog matches by colour

The *"send printing task to"* pop-up maps each sliced filament to a head **by
colour**, against what the printer reports as loaded. A colour no head is
carrying falls back to head 1. A blue slot 4 against an orange head 4 produced
heads `1, 2, 3, 1` — head 4 never engaged, indistinguishable from the bug above.

The manual says so on p.28: the right-hand column is what is actually loaded,
and a filament whose type does not match cannot select that extruder.

`maketest.py` now defaults to the colours actually loaded
(`#1B1B1B, #FFFFFF, #F82D29, #F9903B`) with `--colours` to override.

---

## 4. Colour lives in the painting, not the filament map

`paint_color` is an attribute on the triangles, and Bambu keeps triangles in
`3D/Objects/*.model`. `3D/3dmodel.model` is only the component index and never
carries it.

`has_painting()` checked only `3D/3dmodel.model`, so it reported "no colour
information" for a fully painted project. Believing it, I started inventing
per-object assignments and asking which colour went where — none of which was
necessary. **Fixed: it now scans every `3D/**.model`.**

Worked example, `1plate_3color_parts_AMS.3mf`:

```
3D/Objects/object_1.model  19010 triangles, 13852 painted "8"   (the eyes)
3D/Objects/object_2.model   9063 triangles,  9062 painted "0C"  (the saber)
3D/Objects/object_3.model 144497 triangles,     0 painted       (helmet, body)
```

The eye mesh is two disjoint shells per eye — eyeball 6926 triangles, pupil 2578.
`13852 = 2 x 6926`, so the painted set is exactly both eyeballs and the pupils
are deliberately left **unpainted**, falling back to the object's own slot 1.
That is how you get a black pupil inside a white eye with no second part.

Paint code `8` → slot 2 (white), `0C` → slot 3 (red), unpainted → slot 1 (black).

**Check for painting before concluding a project has no colour data.**

---

## 5. Profile resolution

Two vendors ship a profile named `fdm_filament_common`: Flashforge's says
**2.85 mm**, the Orca library's says **1.75**. Resolving a `Generic PLA @System`
chain against the wrong one gave every conversion 2.85 mm filament plus wrong
temperatures. `inherits` now resolves within the child's own vendor bundle
first (`ProfileLibrary._path` / `_vendor`).

The Orca library also keeps its base profiles in a `base/` subfolder, so the
scan needs `rglob`, not `glob`.

Also fixed: vector settings shorter than the target were padded with their
**last** entry. The machine limit vectors are `[normal, stealth, normal, ...]`,
so that spread the stealth-mode limit across every remaining slot
(20000 mm/s² instead of 30000). Now padded with entry 0, matching what Flash
Studio's own projects contain.

---

## 6. Multi-plate projects are colour stages

A Bambu project split across plates is often one model printed as several jobs
with a **spool swap between them** — slot 1 on the "eyes" plate and slot 1 on
the "helmet" plate are different physical colours despite the same index.
Plate names give it away: `Colored AMS`, `Lightsaber beam`, `eyes`,
`Helmet and pupils`.

Merging those plates onto one toolchanger job cannot copy the slot numbers, or
everything that was slot 1 comes out one colour. `plate_colour_stages()` gives
each distinct `(plate, slot)` pair its own head.

Nothing in the file records **which plates shared a spool**, so when two plates
used the same colour that has to be stated: `--stage-heads 1,3,2,1`.

---

## 7. Current state of the tools

| file | what it does |
|---|---|
| `bambu2ff.py` | the converter |
| `maketest.py` | 4-colour tile test; `--only N` for a single head, `--colours` |
| `learn_shapes.py` | learns Flash Studio's setting shapes from a real project |
| `install_4head_presets.py` | the `4H` filament presets; `--uninstall` |
| `shellsplit.py` | splits a part's disjoint shells into separate parts |

New converter flags, all of them last resorts — **check for painting first**:

- `--stage-heads H,H,...` — head per Bambu plate, in plate order
- `--object-heads NAME=H,...` — assign by object or part name
- `shellsplit.py --rule NAME=BIG/SMALL` — for two colours fused into one mesh
  with no painting

### Verified this session

- Both test files slice to the right toolheads (`--only 4` → T3 only, 2m30s;
  full test → T0–T3, 11m).
- GUI accepts head 4 with the `4H` presets installed.
- `1plate_3color_parts_AMS.3mf` converts with **no flags at all** →
  126.65 g black / 7.91 g white / 3.74 g red, 5h39m. Printing now.
- `4_plates_Colored_AMS.3mf` needs `--stage-heads 1,3,2,1` → three colours.

### Not verified

- No finished physical print yet. The Vader job is ~20% in.
- Pupils print at the **top** of each eye, plate z ≈ 19.2–23.6 mm,
  layers ~96–118 (inferred from mesh geometry, not observed).
- Turning off bed levelling by setting `"bed_leveling": "0"` in
  `Orca-Flashforge.conf` **did not stick** — the dialog re-checked it. The
  checkbox reads from somewhere else; not yet chased down.

### Open

- Where the print dialog actually reads its bed-levelling / flow-calibration
  defaults from.
- Whether the send dialog maps heads correctly on its own now that the test
  colours match the loaded spools.
- Nothing is committed. Working tree has modifications to `bambu2ff.py` and
  `maketest.py`, plus untracked `install_4head_presets.py`, `shellsplit.py`,
  and this file.
