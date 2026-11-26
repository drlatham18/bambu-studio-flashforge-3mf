#!/usr/bin/env python3
"""
Split a 3MF part into one part per disjoint shell, so each can take its own
toolhead.

Some models build two colours into a single mesh. The Vader eye
("OKO 26 cale") is one solid containing the white eyeball and, floating inside
it, the black pupil -- two shells, one part, one filament slot. Assign the part
to a head and the pupil comes out the same colour as the eye; there is no way
to fix that from the filament map, because the slicer has nothing finer than a
part to assign.

This rewrites the archive so each shell becomes its own part. Shells are ranked
largest first, and the caller says which head each rank goes to: for the eye,
`OKO=2/1` is "eyeball on head 2, everything smaller on head 1".

Used by bambu2ff --split-shells; also runnable directly to inspect a model:

    python shellsplit.py file.3mf                 -> report shells per part
    python shellsplit.py file.3mf --rule OKO=2/1  -> write file_split.3mf
"""

import argparse
import collections
import re
import shutil
import sys
import uuid
import zipfile
from pathlib import Path

OBJECT_RE = re.compile(r'<object id="(\d+)"(.*?)</object>', re.S)
VERTEX_RE = re.compile(r'<vertex[^/]*?x="([-\d.eE+]+)"[^/]*?y="([-\d.eE+]+)"'
                       r'[^/]*?z="([-\d.eE+]+)"[^/]*?/>')
TRI_RE = re.compile(r'<triangle([^/]*?)/>')
TRI_V_RE = re.compile(r'v1="(\d+)"\s+v2="(\d+)"\s+v3="(\d+)"')


def _shells(tris, n_verts):
    """Connected components of the triangle mesh, as lists of triangle indices,
    largest first."""
    parent = list(range(n_verts))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b, c in (t[0] for t in tris):
        ra, rb, rc = find(a), find(b), find(c)
        if ra != rb:
            parent[rb] = ra
        rc, ra = find(c), find(a)
        if ra != rc:
            parent[rc] = ra

    groups = collections.defaultdict(list)
    for i, (vs, _) in enumerate(tris):
        groups[find(vs[0])].append(i)
    return sorted(groups.values(), key=len, reverse=True)


def _parse_mesh(body):
    verts = [(m.group(1), m.group(2), m.group(3))
             for m in VERTEX_RE.finditer(body)]
    tris = []
    for m in TRI_RE.finditer(body):
        attrs = m.group(1)
        v = TRI_V_RE.search(attrs)
        if v:
            tris.append(((int(v.group(1)), int(v.group(2)), int(v.group(3))),
                         attrs))
    return verts, tris


def _mesh_xml(verts, tris, keep):
    """Emit <mesh> for the given triangle indices, reindexing vertices."""
    used, remap = [], {}
    for ti in keep:
        for v in tris[ti][0]:
            if v not in remap:
                remap[v] = len(used)
                used.append(v)
    vout = "\n".join('     <vertex x="%s" y="%s" z="%s"/>' % verts[v]
                     for v in used)
    tout = []
    for ti in keep:
        vs, attrs = tris[ti]
        a = TRI_V_RE.sub('v1="%d" v2="%d" v3="%d"'
                         % tuple(remap[v] for v in vs), attrs, count=1)
        tout.append('     <triangle%s/>' % a)
    return ("   <mesh>\n    <vertices>\n%s\n    </vertices>\n"
            "    <triangles>\n%s\n    </triangles>\n   </mesh>\n"
            % (vout, "\n".join(tout)))


def part_names(model_settings):
    """part id -> (owning object id, part name)."""
    out = {}
    for om in re.finditer(r'<object id="(\d+)">(.*?)</object>',
                          model_settings, re.S):
        oid, body = om.group(1), om.group(2)
        for pm in re.finditer(r'<part id="(\d+)"(.*?)</part>', body, re.S):
            nm = re.search(r'key="name"\s+value="([^"]*)"', pm.group(2))
            out[pm.group(1)] = (oid, nm.group(1) if nm else "")
    return out


def report(src):
    z = zipfile.ZipFile(src)
    ms = z.read("Metadata/model_settings.config").decode("utf-8", "replace")
    names = part_names(ms)
    meshes = [n for n in z.namelist() if n.startswith("3D/Objects/")]
    rows = []
    for n in meshes:
        d = z.read(n).decode("utf-8", "replace")
        for m in OBJECT_RE.finditer(d):
            oid, body = m.group(1), m.group(2)
            verts, tris = _parse_mesh(body)
            if not tris:
                continue
            sh = _shells(tris, len(verts))
            rows.append((oid, names.get(oid, ("?", "?"))[1], len(tris), len(sh)))
    return rows


def split(src, dst, rules):
    """rules: [(name substring, [head per shell rank])]"""
    z = zipfile.ZipFile(src)
    entries = {n: z.read(n) for n in z.namelist()}
    ms = entries["Metadata/model_settings.config"].decode("utf-8", "replace")
    model = entries["3D/3dmodel.model"].decode("utf-8", "replace")
    names = part_names(ms)

    # highest object id anywhere, so new ones cannot collide
    next_id = max([int(i) for i in re.findall(r'<object id="(\d+)"', model)]
                  + [int(i) for i in names] + [0]) + 1

    added = []                       # (orig part id, new part id, head)
    done = []
    for pid, (owner, pname) in sorted(names.items(), key=lambda kv: int(kv[0])):
        heads = None
        for pat, hs in rules:
            if pat.lower() in pname.lower():
                heads = hs
                break
        if not heads or len(heads) < 2:
            continue
        for fn in [n for n in entries if n.startswith("3D/Objects/")]:
            d = entries[fn].decode("utf-8", "replace")
            m = re.search(r'<object id="%s"(.*?)</object>' % pid, d, re.S)
            if not m:
                continue
            body = m.group(1)
            verts, tris = _parse_mesh(body)
            sh = _shells(tris, len(verts))
            if len(sh) < 2:
                break
            head_attrs = body[:body.index("<mesh>")] if "<mesh>" in body else ""
            blocks = []
            for rank, keep in enumerate(sh):
                oid = pid if rank == 0 else str(next_id)
                if rank:
                    next_id += 1
                    added.append((pid, oid, heads[min(rank, len(heads) - 1)],
                                  pname, fn))
                blocks.append('<object id="%s"%s%s</object>'
                              % (oid, head_attrs, _mesh_xml(verts, tris, keep)))
            d = d.replace(m.group(0), "\n  ".join(blocks))
            entries[fn] = d.encode("utf-8")
            done.append((pid, pname, len(sh), heads))
            break

    if not added:
        return None, done

    # every component that referenced the original part now needs a sibling
    # component for each new shell, with the same transform
    for orig, new, head, pname, fn in added:
        for cm in list(re.finditer(
                r'<component[^>]*objectid="%s"[^>]*/>' % orig, model)):
            tag = cm.group(0)
            sib = re.sub(r'objectid="%s"' % orig, 'objectid="%s"' % new, tag)
            sib = re.sub(r'p:UUID="[^"]*"', 'p:UUID="%s"' % uuid.uuid4(), sib)
            model = model.replace(tag, tag + "\n    " + sib, 1)

    # the shell that kept the original part id takes the first head in the rule
    for pid, pname, n, heads in done:
        pm = re.search(r'<part id="%s"(.*?)</part>' % pid, ms, re.S)
        if not pm:
            continue
        body = pm.group(1)
        if re.search(r'key="extruder"', body):
            body = re.sub(r'key="extruder"\s+value="\d+"',
                          'key="extruder" value="%d"' % heads[0], body)
        else:
            body = body.rstrip() + \
                '\n      <metadata key="extruder" value="%d"/>\n    ' % heads[0]
        ms = ms.replace(pm.group(0), '<part id="%s"%s</part>' % (pid, body), 1)

    # and model_settings needs a part for each new shell, carrying its head
    for orig, new, head, pname, fn in added:
        pm = re.search(r'<part id="%s"(.*?)</part>' % orig, ms, re.S)
        if not pm:
            continue
        body = pm.group(1)
        body = re.sub(r'key="name"\s+value="[^"]*"',
                      'key="name" value="%s shell %s"' % (pname, new), body)
        if re.search(r'key="extruder"', body):
            body = re.sub(r'key="extruder"\s+value="\d+"',
                          'key="extruder" value="%d"' % head, body)
        else:
            body = body.rstrip() + \
                '\n      <metadata key="extruder" value="%d"/>\n    ' % head
        ms = ms.replace(pm.group(0),
                        pm.group(0) + '\n    <part id="%s"%s</part>'
                        % (new, body), 1)

    entries["Metadata/model_settings.config"] = ms.encode("utf-8")
    entries["3D/3dmodel.model"] = model.encode("utf-8")

    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as out:
        for n, data in entries.items():
            out.writestr(n, data)
    return dst, done


def parse_rules(text):
    rules = []
    for item in text.split(","):
        pat, _, heads = item.rpartition("=")
        rules.append((pat.strip(), [int(h) for h in heads.split("/")]))
    return rules


def main(argv=None):
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src")
    ap.add_argument("--rule", action="append", default=[],
                    help='NAME=BIG/SMALL, e.g. "OKO=2/1"')
    ap.add_argument("-o", "--output")
    a = ap.parse_args(argv)

    src = Path(a.src)
    if not a.rule:
        print("%s" % src.name)
        for oid, name, tris, shells in report(src):
            print("  part %-4s %-30s %7d triangles  %d shell(s)"
                  % (oid, name[:30], tris, shells))
        return 0

    rules = parse_rules(",".join(a.rule))
    dst = Path(a.output) if a.output else src.with_name(src.stem + "_split.3mf")
    out, done = split(src, dst, rules)
    for pid, pname, n, heads in done:
        print("  part %s %r -> %d shells, heads %s"
              % (pid, pname, n, "/".join(str(h) for h in heads)))
    if not out:
        print("  nothing matched; no file written")
        return 1
    print("  -> %s" % out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
