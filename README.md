# Bambu Studio to Flashforge 3MF converter (bambu2ff)

Convert a **Bambu Studio** or **MakerWorld** multicolor **AMS** `.3mf` project so **Flash Studio** or **Orca-Flashforge** can open and slice it for the **Flashforge Creator 5 Pro** (four toolheads).

This is the complete converter line, including the head 3 and head 4 preset fix. Drag a `.3mf` onto `Convert.bat` on Windows, run `python bambu2ff.py model.3mf` on the command line, or build the optional macOS window with `bash macos/install.sh`.

Bambu Lab, Bambu Studio, AMS, Flashforge, Creator 5 Pro, Flash Studio, and OrcaSlicer are trademarks of their owners. This is an independent conversion tool. It is not affiliated with, sponsored by, or endorsed by Bambu Lab or Flashforge.

## Why it exists

Bambu Studio does not slice for a Flashforge Creator 5 Pro. A raw Bambu `.3mf` often pins every color to toolhead 1, and stock Flash Studio rejects heads 3 and 4 in Manual mode because `filament_printable` still uses a two-nozzle default. This converter keeps the model and color painting, rebuilds machine settings from the Flashforge profiles already on your computer, maps colors onto the four toolheads, and can merge multi-plate AMS jobs onto one toolchanger plate.

## Requirements

- Python 3.8+, standard library only for the converter itself (`pip` is not required)
- Flash Studio or Orca-Flashforge installed, so Creator 5 Pro profiles are present
- Run `python install_4head_presets.py` once per machine, or heads 3 and 4 will not work in the GUI

Vendor slicer profiles are **not** bundled here. The tool reads the ones you already installed.

## Use it

```bash
python install_4head_presets.py          # once, so heads 3 and 4 are allowed
python bambu2ff.py "model.3mf"
python bambu2ff.py *.3mf -o converted
python bambu2ff.py --list                # printers / processes available
python maketest.py                       # ~7 min, ~3 g, one tile per toolhead
```

On Windows you can drop `.3mf` files on `Convert.bat`. Output is written beside the input as `<name>_FF_Creator5Pro.3mf`.

On a Mac:

```bash
python3 bambu2ff.py input.3mf
bash macos/install.sh                    # builds Bambu2FF.app on your Desktop
```

The macOS app uses this checkout and `/usr/bin/python3`. Flash Studio and its Creator 5 Pro profiles must be installed.

Then open the converted file in Flash Studio with **File → Open Project** (not “import as a model”), slice it, and confirm the send-to-printer dialog matches the filaments actually loaded.

## Setup on a new machine

See `SETUP.md` for the full first-run sequence. The step people miss is `install_4head_presets.py`. `NOTES.md` explains why head 4 failed and where color painting actually lives in a `.3mf`.

## Tests

```bash
python -m unittest -q test_safety test_model_edits
```

15 tests pass on this converter line. A later Mac packaging line (Bambu2FF 4.4) has additional preflight tests, but it does **not** include the head 3/4 preset installer and should be rebased onto this source before a public app release. A successful slice is necessary, not sufficient; open the file in the Flash Studio GUI too. A physical acceptance print is still pending.

## Optional AI part-color chat

The macOS app can offer an **AI model chat** that uses the computer’s existing Codex / ChatGPT sign-in. No API key is embedded. It sends a part/color inventory, not the full mesh. This is optional and is not required for conversion.

## Trademarks and license

The code in this repository is released under the MIT License. It does not include Bambu or Flashforge logos, card art, or the vendor’s printer profile files. `orca_shapes.json` is a learned table of setting names and shapes produced from Flash Studio, used so conversions drop Bambu-only keys instead of guessing. Re-run `learn_shapes.py` after a Flash Studio update.

Use the official names only to describe compatibility: Bambu Studio AMS `.3mf` → Flashforge Creator 5 Pro / Flash Studio / Orca-Flashforge.
