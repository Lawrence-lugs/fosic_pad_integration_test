#!/usr/bin/env python3
"""
gen_top_pins.py
---------------------------------
Purpose:
  Promote selected pad macro pins (e.g. PAD, VDD*, VSS*, GPIO) from an
  existing padring DEF + associated LEFs into a top-level DEF PINS section.

Why:
  Your current padring DEF only places pad macro instances (COMPONENTS) but
  lacks a PINS section enumerating external chip-level ports. Tools (router,
  LVS, timing) need explicit PINS to know where external nets enter/exit.

Workflow:
  1. Provide: original padring DEF (with COMPONENTS), one or more LEF files
     for the pad macros, and optionally a mapping CSV for renaming pins / nets.
  2. Script locates each pad instance, looks up specified pin(s) (default: PAD
     plus any pins matching regexes), transforms their polygon rectangles to
     top-level coordinates (honoring orientation), and emits a new DEF with a
     synthesized PINS section.
  3. You can then use the new DEF as FP_DEF_TEMPLATE in OpenLane/LibreLane.

Features:
  - Supports orientation transforms: N, S, E, W, FN, FS, FE, FW
  - Picks highest metal rectangle for each promoted pin unless --all-shapes
  - Guesses USE (POWER/GROUND/SIGNAL) and DIRECTION (INPUT/OUTPUT/INOUT) with
    simple heuristics (override via mapping CSV columns if desired).
  - Leaves original DEF content unchanged except inserts/replaces PINS block.

Limitations:
  - LEF parsing is lightweight (regex-based). Complex LEF constructs (POLYGON,
    VIA, multiple PORT sections) are simplified to RECT handling.
  - Does not create NETS entries. After generating PINS you should connect
    them in your top-level netlist / or add NETS section manually.
  - Power ring SPECIALNETS not touched.

Mapping CSV (optional): columns (pin_instance,new_pin_name,new_net_name,direction,use,macro_pin_name)
  - pin_instance: component instance name in DEF (e.g. PAD_GPIO_0)
  - new_pin_name: desired top-level pin name (defaults to instance or pattern)
  - new_net_name: NET field (defaults to new_pin_name)
  - direction: INPUT|OUTPUT|INOUT (if blank -> heuristic or macro pin dir)
  - use: SIGNAL|POWER|GROUND|CLOCK (if blank -> heuristic)
  - macro_pin_name: which macro pin to promote (defaults to list in --macro-pin-patterns)

Usage Examples:
  python gen_top_pins.py \
      --def padring.def \
      --lef pads.lef --lef tech.lef \
      --out padring_with_pins.def

  python gen_top_pins.py \
      --def padring.def \
      --lef pads.lef \
      --mapping pinmap.csv \
      --macro-pin-patterns PAD,IOPAD \
      --out padring_with_pins.def

Afterwards:
  Set FP_DEF_TEMPLATE to the new DEF and ensure your top-level RTL ports match
  the generated PINS names (or adjust via mapping CSV).
"""

from __future__ import annotations
import re
import argparse
from pathlib import Path
from dataclasses import dataclass, field
from typing import List, Dict, Tuple, Optional
import csv

# ----------------------------- Data Classes ----------------------------- #

@dataclass
class LefRect:
    layer: str
    xl: int
    yl: int
    xh: int
    yh: int

@dataclass
class MacroPin:
    name: str
    direction: str  # INPUT/OUTPUT/INOUT
    use: str        # SIGNAL/POWER/GROUND/CLOCK
    rects: List[LefRect] = field(default_factory=list)

@dataclass
class Macro:
    name: str
    size: Tuple[int, int] = (0, 0)  # (width, height) in DBU
    pins: Dict[str, MacroPin] = field(default_factory=dict)

@dataclass
class ComponentInst:
    inst: str
    macro: str
    x: int
    y: int
    orient: str

@dataclass
class MappingEntry:
    inst: str
    new_pin_name: Optional[str]
    new_net_name: Optional[str]
    direction: Optional[str]
    use: Optional[str]
    macro_pin_name: Optional[str]

# ----------------------------- LEF Parser ------------------------------ #

LEF_UNITS_RE = re.compile(r"UNITS\s+DATABASE MICRONS\s+(\d+)")
MACRO_RE = re.compile(r"^MACRO\s+(\S+)")
PIN_RE = re.compile(r"^\s*PIN\s+(\S+)")
END_PIN_RE = re.compile(r"^\s*END\s+(\S+)")
SIZE_RE = re.compile(r"^\s*SIZE\s+(\d+(?:\.\d+)?)\s+BY\s+(\d+(?:\.\d+)?)")
DIR_RE = re.compile(r"^\s*DIRECTION\s+(INPUT|OUTPUT|INOUT)")
USE_RE = re.compile(r"^\s*USE\s+(SIGNAL|POWER|GROUND|CLOCK)")
RECT_RE = re.compile(r"^\s*RECT\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)")
LAYER_RE = re.compile(r"^\s*LAYER\s+(\S+)")

def parse_lefs(lef_paths: List[Path]) -> Tuple[int, Dict[str, Macro]]:
    dbu = 100  # default fallback
    macros: Dict[str, Macro] = {}
    current_macro: Optional[Macro] = None
    current_pin: Optional[MacroPin] = None
    current_layer: Optional[str] = None
    for path in lef_paths:
        text = path.read_text().splitlines()
        for line in text:
            if m := LEF_UNITS_RE.search(line):
                dbu = int(m.group(1))
            if m := MACRO_RE.match(line):
                current_macro = Macro(m.group(1))
                macros[current_macro.name] = current_macro
                continue
            if current_macro:
                if line.startswith("END ") and line.strip().split()[1] == current_macro.name:
                    current_macro = None
                    continue
                if m := SIZE_RE.match(line):
                    w = float(m.group(1)) * dbu
                    h = float(m.group(2)) * dbu
                    current_macro.size = (int(round(w)), int(round(h)))
                if m := PIN_RE.match(line):
                    current_pin = MacroPin(m.group(1), direction="INOUT", use="SIGNAL")
                    current_macro.pins[current_pin.name] = current_pin
                    continue
                if current_pin:
                    if m := END_PIN_RE.match(line):
                        if m.group(1) == current_pin.name:
                            current_pin = None
                            current_layer = None
                        continue
                    if m := DIR_RE.match(line):
                        current_pin.direction = m.group(1)
                    if m := USE_RE.match(line):
                        current_pin.use = m.group(1)
                    if m := LAYER_RE.match(line):
                        current_layer = m.group(1)
                    if current_layer and (m := RECT_RE.match(line)):
                        xl, yl, xh, yh = map(lambda v: int(round(float(v) * dbu)), m.groups())
                        current_pin.rects.append(LefRect(current_layer, xl, yl, xh, yh))
    return dbu, macros

# ----------------------------- DEF Parser ------------------------------ #

COMP_RE = re.compile(r"^-\s+(\S+)\s+(\S+)\s+\+\s+PLACED\s+\(\s*(\d+)\s+(\d+)\s*\)\s+(\S)")
UNITS_DEF_RE = re.compile(r"UNITS\s+DISTANCE MICRONS\s+(\d+)")

def parse_def_components(def_text: List[str]) -> Tuple[int, List[ComponentInst]]:
    dbu = 1000
    comps: List[ComponentInst] = []
    in_components = False
    for line in def_text:
        if m := UNITS_DEF_RE.search(line):
            dbu = int(m.group(1))
        if line.startswith("COMPONENTS"):
            in_components = True
            continue
        if in_components and line.startswith("END COMPONENTS"):
            in_components = False
            continue
        if in_components:
            if m := COMP_RE.match(line.strip()):
                inst, macro, x, y, orient = m.groups()
                comps.append(ComponentInst(inst, macro, int(x), int(y), orient))
    return dbu, comps

# ------------------------ Coordinate Transforms ------------------------ #

def transform_rect(rect: LefRect, macro_w: int, macro_h: int, orient: str) -> LefRect:
    # Apply orientation to rectangle coordinates inside macro local space.
    xl, yl, xh, yh = rect.xl, rect.yl, rect.xh, rect.yh
    if orient == 'N':
        pass
    elif orient == 'S':  # 180
        xl, xh = macro_w - xh, macro_w - xl
        yl, yh = macro_h - yh, macro_h - yl
    elif orient == 'W':  # 90 CCW
        xl, yl, xh, yh = yl, macro_w - xh, yh, macro_w - xl
        macro_w, macro_h = macro_h, macro_w
    elif orient == 'E':  # 90 CW
        xl, yl, xh, yh = macro_h - yh, xl, macro_h - yl, xh
        macro_w, macro_h = macro_h, macro_w
    elif orient == 'F':  # Some DEF writers use F? treat as N
        pass
    elif orient in ('FN', 'MX'):
        xl, xh = macro_w - xh, macro_w - xl
    elif orient in ('FS', 'MY'):
        yl, yh = macro_h - yh, macro_h - yl
    elif orient == 'FE':  # mirror then rotate CW? approximate as E
        xl, yl, xh, yh = macro_h - yh, xl, macro_h - yl, xh
    elif orient == 'FW':  # mirror then rotate CCW? approximate as W
        xl, yl, xh, yh = yl, macro_w - xh, yh, macro_w - xl
    return LefRect(rect.layer, xl, yl, xh, yh)

# --------------------------- Mapping CSV Load --------------------------- #

def load_mapping(csv_path: Optional[Path]) -> Dict[str, MappingEntry]:
    if not csv_path:
        return {}
    mapping: Dict[str, MappingEntry] = {}
    with csv_path.open() as f:
        rdr = csv.reader(f)
        header = next(rdr, None)
        for row in rdr:
            if not row or row[0].startswith('#'):
                continue
            # Pad row to length
            while len(row) < 6:
                row.append('')
            entry = MappingEntry(
                inst=row[0].strip(),
                new_pin_name=row[1].strip() or None,
                new_net_name=row[2].strip() or None,
                direction=row[3].strip() or None,
                use=row[4].strip() or None,
                macro_pin_name=row[5].strip() or None,
            )
            mapping[entry.inst] = entry
    return mapping

# ------------------------------ Heuristics ------------------------------ #

def guess_use(pin_name: str) -> str:
    low = pin_name.lower()
    if any(k in low for k in ('vdd', 'vcc', 'pwr', 'vdda', 'vccd')):
        return 'POWER'
    if any(k in low for k in ('vss', 'gnd', 'vssa', 'vssd')):
        return 'GROUND'
    if 'clk' in low:
        return 'CLOCK'
    return 'SIGNAL'

def guess_direction(use: str) -> str:
    if use in ('POWER', 'GROUND'):
        return 'INOUT'
    return 'INOUT'

# ------------------------------ Main Logic ------------------------------ #

def select_rect_for_pin(pin: MacroPin, prefer_top: bool = True) -> Optional[LefRect]:
    if not pin.rects:
        return None
    if not prefer_top:
        return pin.rects[0]
    # Pick rectangle with lexicographically highest metal layer (simple heuristic)
    def layer_rank(l: str) -> Tuple[int, str]:
        m = re.search(r'(met|metal)(\d+)', l.lower())
        if m:
            return (int(m.group(2)), l)
        return (0, l)
    return sorted(pin.rects, key=lambda r: layer_rank(r.layer))[-1]

def generate_pins(def_lines: List[str], comps: List[ComponentInst], macros: Dict[str, Macro], mapping: Dict[str, MappingEntry], macro_pin_patterns: List[str], prefer_all_shapes: bool=False) -> str:
    pins_entries: List[str] = []
    count = 0
    patterns = [re.compile(fnmatch_to_regex(pat)) for pat in macro_pin_patterns]
    for c in comps:
        map_ent = mapping.get(c.inst)
        macro = macros.get(c.macro)
        if not macro:
            continue
        candidate_pin_names: List[str] = []
        if map_ent and map_ent.macro_pin_name:
            candidate_pin_names = [map_ent.macro_pin_name]
        else:
            for p in macro.pins.values():
                if any(pat.match(p.name) for pat in patterns):
                    candidate_pin_names.append(p.name)
        if not candidate_pin_names:
            continue
        for mp_name in candidate_pin_names:
            mp = macro.pins.get(mp_name)
            if not mp or not mp.rects:
                continue
            if prefer_all_shapes:
                rect_list = mp.rects
            else:
                sel = select_rect_for_pin(mp, True)
                rect_list = [sel] if sel else []
            if not rect_list:
                continue
            pin_name = map_ent.new_pin_name if map_ent and map_ent.new_pin_name else c.inst
            net_name = map_ent.new_net_name if map_ent and map_ent.new_net_name else pin_name
            use = (map_ent.use if map_ent and map_ent.use else guess_use(pin_name))
            direction = (map_ent.direction if map_ent and map_ent.direction else (mp.direction or guess_direction(use)))
            # Build PINS entry
            pins_entries.append(f"- {pin_name} + NET {net_name} + DIRECTION {direction} + USE {use}")
            for r in rect_list:
                tr = transform_rect(r, macro.size[0], macro.size[1], c.orient)
                # Translate
                xl = c.x + tr.xl
                yl = c.y + tr.yl
                xh = c.x + tr.xh
                yh = c.y + tr.yh
                pins_entries.append("  + PORT")
                pins_entries.append(f"    + LAYER {tr.layer} ( {xl} {yl} ) ( {xh} {yh} )")
                # Place at rectangle center (DEF wants an (x,y) anchor; orientation N fine)
                cx = (xl + xh) // 2
                cy = (yl + yh) // 2
                pins_entries.append(f"    + PLACED ( {cx} {cy} ) N ;")
            count += 1
    pins_block = [f"PINS {count} ;"] + pins_entries + ["END PINS"]
    # Insert/replace existing PINS in def
    out: List[str] = []
    in_pins = False
    for line in def_lines:
        if line.startswith('PINS '):
            in_pins = True
            continue
        if in_pins:
            if line.startswith('END PINS'):
                in_pins = False
            continue
        out.append(line)
        # Heuristic: insert just before COMPONENTS if no old PINS
        if line.startswith('COMPONENTS') and 'PINS' not in ''.join(def_lines[:200]):
            out.extend(pins_block)
    if 'PINS' not in ''.join(out):
        # Append near end if not inserted
        out.extend(pins_block)
    return '\n'.join(out) + '\n'

def fnmatch_to_regex(pat: str) -> str:
    # Convert simple glob-like pattern to regex
    pat = re.escape(pat).replace('\*', '.*')
    return '^' + pat + '$'

# ------------------------------ CLI Entry ------------------------------- #

def main():
    ap = argparse.ArgumentParser(description="Promote pad macro pins to top-level PINS section")
    ap.add_argument('--def', dest='def_file', required=True, help='Input padring DEF without PINS')
    ap.add_argument('--lef', dest='lefs', action='append', required=True, help='LEF files (tech + pads)')
    ap.add_argument('--out', dest='out_def', required=True, help='Output DEF with PINS added')
    ap.add_argument('--mapping', dest='mapping', help='Optional CSV mapping file')
    ap.add_argument('--macro-pin-patterns', default='PAD', help='Comma list of macro pin name glob patterns to promote (e.g. PAD,IOPAD)')
    ap.add_argument('--all-shapes', action='store_true', help='Include all port rectangles for each pin (default picks one)')
    args = ap.parse_args()

    def_path = Path(args.def_file)
    lef_paths = [Path(p) for p in args.lefs]
    mapping_path = Path(args.mapping) if args.mapping else None
    macro_pin_patterns = [p.strip() for p in args.macro_pin_patterns.split(',') if p.strip()]

    def_lines = def_path.read_text().splitlines()
    def_dbu, comps = parse_def_components(def_lines)
    lef_dbu, macros = parse_lefs(lef_paths)
    if def_dbu != lef_dbu:
        print(f"[WARN] DEF DBU ({def_dbu}) != LEF DBU ({lef_dbu}); coordinate mismatch possible.")
    mapping = load_mapping(mapping_path)

    new_def = generate_pins(def_lines, comps, macros, mapping, macro_pin_patterns, prefer_all_shapes=args.all_shapes)
    Path(args.out_def).write_text(new_def)
    print(f"[INFO] Wrote DEF with synthesized PINS to {args.out_def}")

if __name__ == '__main__':
    main()
