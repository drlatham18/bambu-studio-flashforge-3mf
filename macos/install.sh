#!/bin/bash
set -euo pipefail
project_dir="$(cd "$(dirname "$0")/.." && pwd)"
app_path="${1:-$HOME/Desktop/Bambu2FF.app}"
build_dir="$(mktemp -d)"
trap 'rm -rf "$build_dir"' EXIT
mkdir -p "$build_dir/Bambu2FF.app/Contents/MacOS" "$build_dir/Bambu2FF.app/Contents/Resources"
for backend in bambu2ff.py ai_chat.py model_edits.py orca_shapes.json; do
    cp "$project_dir/$backend" "$build_dir/Bambu2FF.app/Contents/Resources/"
done
cp "$project_dir/macos/Bambu2FF.swift" "$build_dir/main.swift"
swiftc "$build_dir/main.swift" "$project_dir/macos/ModelChat.swift" -framework Cocoa -o "$build_dir/Bambu2FF.app/Contents/MacOS/Bambu2FF"
/usr/bin/python3 - "$project_dir" "$build_dir/Bambu2FF.app/Contents/Info.plist" <<'PY'
import plistlib,sys
from pathlib import Path
Path(sys.argv[2]).write_bytes(plistlib.dumps({
 'CFBundleName':'Bambu2FF','CFBundleDisplayName':'Bambu2FF',
 'CFBundleIdentifier':'io.github.drlatham18.bambu2ff',
 'CFBundleExecutable':'Bambu2FF','CFBundlePackageType':'APPL',
 'CFBundleVersion':'3','CFBundleShortVersionString':'3.0',
 'NSHighResolutionCapable':True,'NSPrincipalClass':'NSApplication',
 'Bambu2FFProjectPath':sys.argv[1],
 'CFBundleDocumentTypes':[{'CFBundleTypeName':'3MF project','CFBundleTypeExtensions':['3mf'],'CFBundleTypeRole':'Viewer'}]
}))
PY
codesign --force --sign - "$build_dir/Bambu2FF.app"
# Replace only the requested application; the source checkout remains intact.
if [ -e "$app_path" ]; then
    if [ ! -f "$app_path/Contents/Info.plist" ]; then
        echo "Refusing to replace a path that is not an application: $app_path" >&2
        exit 1
    fi
    mv "$app_path" "$build_dir/previous.app"
fi
mkdir -p "$(dirname "$app_path")"
cp -R "$build_dir/Bambu2FF.app" "$app_path"
echo "Installed: $app_path"
