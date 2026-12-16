#!/usr/bin/env python3
"""pbr_table.py - rewrites pbr_materials.json from a researched PBR materials table (a Markdown table, one row per
surface type: Type | Albedo sRGB | Roughness | Metal | Physical extras | Notes | Status, then a "## Sources" list).

  python3 imagegen/pbr_table.py MATERIALS.md            rewrite imagegen/pbr_materials.json
  python3 imagegen/pbr_table.py MATERIALS.md --check    exit 1 if the file is not what the table makes

Who owns what in pbr_materials.json:
  - the table: rough_range, albedo, ior, clearcoat, sheen, src, basis (measured, derived, engine practice or
    authored), and metal (0 or 1);
  - the presets themselves: the name, "row" (the table type it follows, or null for a preset with no row yet),
    "var", "detail", "pick" + "pick_why" (one roughness inside the row's range; without it rough is the middle
    of the range, as the engine does for an unauthored material), and metal "edges" (worn ridges on a painted metal).
A table row that no preset follows gets a new preset named after it ("-" becomes "_"), with var 0.1.
A preset's "version" becomes the file version whenever its rough or metal changes, so a bake can tell old maps apart.
"""
import argparse
import json
import re
import sys
from pathlib import Path

FILE_VERSION = 3
OUT = Path(__file__).resolve().parent / "pbr_materials.json"
NEW_VAR = 0.1
DOC = ("Starting points for pbr: rough = base roughness 0-1, var = how much cavities and albedo detail add on top, "
       "metal = 0, 1 or \"edges\" (worn ridges), detail (optional, -1 to 1) = roughness the albedo's fine marks add, "
       "default var x 0.5; negative = lighter marks are rougher. Each preset follows one row of our researched PBR "
       "table (\"row\"): rough is the middle of the row's sourced range unless \"pick\" names a value inside it, and "
       "rough_range, albedo (8-bit sRGB of the brightest channel), ior and src copy the row; source ids are in "
       "\"sources\". A preset with row null has no researched row yet and keeps its hand-picked numbers. Written by "
       "imagegen/pbr_table.py: change var, detail, pick or row here, never rough, then rerun it.")
NUM = r"(\d+(?:\.\d+)?)"
CITE = r"(?: \[([^\]]*)\])?"


def ids(cite):
    return [s.strip() for s in cite.split(",")] if cite else []


def num(s):
    f = float(s)
    return int(f) if f == int(f) and "." not in s else f


def parse_range(cell, what):
    m = re.fullmatch(NUM + "-" + NUM + CITE, cell)
    if not m:
        raise ValueError(f"{what}: can't read {cell!r} as 'lo-hi [sources]'")
    lo, hi = num(m.group(1)), num(m.group(2))
    if lo > hi:
        raise ValueError(f"{what}: range {lo}-{hi} runs backwards")
    return [lo, hi], ids(m.group(3))


def parse_table(text):
    """({type: row}, {source id: text}). Rows whose albedo cell is '-' wait for research and are left out."""
    rows, sources, in_sources = {}, {}, False
    for line in text.splitlines():
        if line.startswith("## "):
            in_sources = line.strip() == "## Sources"
            continue
        if in_sources:
            m = re.match(r"- ([A-Z0-9]+): (.*)", line)
            if m:
                sources[m.group(1)] = m.group(2).strip()
            continue
        if not line.startswith("| ") or line.startswith("| Type ") or line.startswith("|---"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 7:
            raise ValueError(f"table row with {len(cells)} cells, expected 7: {line[:80]}")
        kind, albedo, rough, metal, extras, _, status = cells
        if albedo == "-":
            continue
        row = {}
        row["albedo"], _ = parse_range(albedo, f"{kind} albedo")
        row["rough_range"], row["src"] = parse_range(rough, f"{kind} roughness")
        m = re.fullmatch(r"([01])" + CITE, metal)
        if not m:
            raise ValueError(f"{kind} metal: can't read {metal!r}")
        row["metal"] = int(m.group(1))
        m = re.search(r"IOR " + NUM, extras)
        if m:
            row["ior"] = num(m.group(1))
        m = re.search(r"clearcoat " + NUM + " at " + NUM, extras)
        if m:
            row["clearcoat"] = {"amount": num(m.group(1)), "roughness": num(m.group(2))}
        m = re.search(r"sheen " + NUM + " at " + NUM + r", (#[0-9a-fA-F]{6})", extras)
        if m:
            row["sheen"] = {"amount": num(m.group(1)), "roughness": num(m.group(2)), "color": m.group(3)}
        m = re.search(r"\(([^)]+)\)", status)    # "in use" = measured; "in use (derived|engine practice|authored)"
        row["basis"] = m.group(1) if m else "measured"
        rows[kind] = row
    if not rows:
        raise ValueError("no table rows found")
    return rows, sources


def public_source(text):
    """A source's public link, or a plain note for our own research files (they are not in this repo)."""
    m = re.search(r"https?://\S+", text)
    return text if m else "our own research notes (not public)"


def build(rows, sources, old, table_note=None):
    """The new pbr_materials.json content from the table rows and the current file (for the presets' own fields)."""
    presets = {}
    followed = set()
    for name, p in old["presets"].items():
        if "row" not in p:
            raise ValueError(f"preset {name} has no \"row\": name the table type it follows, or null")
        kind = p["row"]
        if kind is None:          # no researched row yet: left exactly as it is
            presets[name] = dict(p)
            continue
        if kind not in rows:
            raise ValueError(f"preset {name} follows {kind!r}, which the table has no row for")
        followed.add(kind)
        presets[name] = from_row(name, p, rows[kind])
    for kind, row in rows.items():
        if kind not in followed:
            name = kind.replace("-", "_")
            if name in presets:
                raise ValueError(f"new row {kind} would be preset {name}, which already follows another row")
            presets[name] = from_row(name, {"row": kind, "var": NEW_VAR}, row)
    used = sorted({s for p in presets.values() for s in p.get("src", [])})
    missing = [s for s in used if s not in sources]
    if missing:
        raise ValueError(f"source ids with no entry under '## Sources': {', '.join(missing)}")
    out = {"version": FILE_VERSION, "_doc": DOC}
    if table_note:
        out["table"] = table_note
    out["sources"] = {s: public_source(sources[s]) for s in used}
    out["presets"] = presets
    return out


def from_row(name, p, row):
    lo, hi = row["rough_range"]
    if "pick" in p:
        rough = p["pick"]
        if not (lo <= rough <= hi):
            raise ValueError(f"preset {name}: pick {rough} is outside its row's range {lo}-{hi}")
        if not p.get("pick_why"):
            raise ValueError(f"preset {name}: a pick needs a pick_why")
    else:
        rough = round((lo + hi) / 2, 3)
    metal = "edges" if p.get("metal") == "edges" else row["metal"]
    changed = p.get("rough") != rough or p.get("metal") != metal
    q = {"version": FILE_VERSION if changed or "version" not in p else p["version"], "row": p["row"],
         "rough": rough, "var": p["var"], "metal": metal}
    for key in ("detail", "pick", "pick_why"):
        if key in p:
            q[key] = p[key]
    q["rough_range"] = row["rough_range"]
    q["albedo"] = row["albedo"]
    for key in ("ior", "clearcoat", "sheen"):
        if key in row:
            q[key] = row[key]
    q["src"] = row["src"]
    if "basis" in row:
        q["basis"] = row["basis"]
    return q


def dumps(data):
    """One preset per line, like the hand-written file was, so a diff shows which presets moved."""
    head = {k: v for k, v in data.items() if k != "presets"}
    lines = ["{"]
    for k, v in head.items():
        if k == "sources":
            lines.append('  "sources": {')
            items = list(v.items())
            for i, (sid, text) in enumerate(items):
                lines.append(f"    {json.dumps(sid)}: {json.dumps(text)}{',' if i < len(items) - 1 else ''}")
            lines.append("  },")
        else:
            lines.append(f"  {json.dumps(k)}: {json.dumps(v)},")
    lines.append('  "presets": {')
    items = list(data["presets"].items())
    width = max(len(json.dumps(n)) for n, _ in items) + 1
    for i, (name, p) in enumerate(items):
        lines.append(f"    {(json.dumps(name) + ':').ljust(width)} {json.dumps(p)}{',' if i < len(items) - 1 else ''}")
    lines += ["  }", "}", ""]
    text = "\n".join(lines)
    assert json.loads(text) == data
    return text


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("table", help="the Markdown materials table (MATERIALS.md)")
    ap.add_argument("--out", default=str(OUT), help="the presets file (default imagegen/pbr_materials.json)")
    ap.add_argument("--from", dest="note", help="where the table came from, kept in the file, e.g. 'engine abc1234'")
    ap.add_argument("--check", action="store_true", help="change nothing; exit 1 if the file differs from the table")
    a = ap.parse_args(argv)
    rows, sources = parse_table(Path(a.table).read_text(encoding="utf-8"))
    out = Path(a.out)
    old_text = out.read_text(encoding="utf-8")
    old = json.loads(old_text)
    note = a.note if a.note is not None else old.get("table")
    text = dumps(build(rows, sources, old, note))
    if a.check:
        if text != old_text:
            print(f"{out.name} differs from the table: rerun without --check", file=sys.stderr)
            return 1
        print(f"{out.name} matches the table ({len(rows)} rows)")
        return 0
    out.write_text(text, encoding="utf-8")
    moved = [n for n, p in json.loads(text)["presets"].items() if old["presets"].get(n, {}).get("rough") != p["rough"]]
    print(f"wrote {out.name}: {len(rows)} rows, {len(json.loads(text)['presets'])} presets, "
          f"rough moved or new: {', '.join(moved) or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
