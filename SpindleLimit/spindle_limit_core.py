"""
Pure logic for the Spindle Limit Fusion script - no Fusion imports, so it
can be unit-tested outside Fusion (see test_spindle_limit_core.py).

The rule, for every milling operation:

    target rpm = min(original rpm, machine max rpm)
    ratio      = target rpm / original rpm
    every feedrate (mm/min or in/min) and the surface speed  x ratio
    feed per tooth and feed per revolution                   unchanged

so the chip load stays exactly what was programmed and only the speed of the cut
changes. With "raise tagged tools" on, a preset whose description carries a
full-speed tag (see FULL_TAG_RE) has its full (uncapped) speed read from it and

    target rpm = min(max(original rpm, tagged full rpm), machine max rpm)

Everything is computed from the operation's ORIGINAL values, which are saved on
the operation the first time the script touches it. So running it again for a
different machine moves both down and back up, and never compounds.
"""
import json
import math
import re

ATTR_GROUP = "SpindleLimit"
ATTR_ORIGINAL = "original"      # {param: [expression, value]} before the first change
ATTR_APPLIED = "applied"        # {param: expression} as this script last left them
ATTR_INFO = "info"              # human-readable record of the last run

SPINDLE = "tool_spindleSpeed"
RAMP_SPINDLE = "tool_rampSpindleSpeed"
# Scale with the spindle speed.
SCALE_MAIN = ("tool_surfaceSpeed", "tool_feedCutting", "tool_feedEntry", "tool_feedExit",
              "tool_feedPlunge", "tool_feedTransition")
# Scale with the ramp spindle speed.
SCALE_RAMP = ("tool_feedRamp",)
# Must come out unchanged - this is the chip load the whole method preserves.
INVARIANT = ("tool_feedPerTooth", "tool_feedPerRevolution")
# tool_feedRetract is deliberately left alone: it is not a cutting feed.

TRACKED = (SPINDLE, RAMP_SPINDLE) + SCALE_MAIN + SCALE_RAMP
SPINDLE_UNITS = ("", "rpm")

# Full-speed tag at the end of a preset description: "[FULL rpm=16806.8 sfm=550]",
# optionally with a library prefix, e.g. "[ACME-FULL rpm=... sfm=...]".
FULL_TAG_RE = re.compile(
    r"\[(?:[A-Za-z0-9_]+-)?FULL rpm=(?P<rpm>[0-9.]+) sfm=(?P<sfm>[0-9.]+)\]")

_LITERAL_RE = re.compile(
    r"^\s*(?P<num>[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*(?P<unit>[A-Za-z][A-Za-z/]*)?\s*$")

VERIFY_REL_TOL = 1e-4


def parse_literal(expr):
    """'36 in/min' -> (36.0, 'in/min'); '15000' -> (15000.0, ''); a formula -> None."""
    if expr is None:
        return None
    m = _LITERAL_RE.match(expr)
    if not m:
        return None
    return float(m["num"]), m["unit"] or ""


def format_literal(num, unit):
    txt = f"{num:.10g}"
    return f"{txt} {unit}" if unit else txt


def full_rpm_from_tool_json(tool_json, preset_id=None, preset_name=None):
    """The full (uncapped) rpm tagged on the operation's preset, or None."""
    if not tool_json:
        return None
    try:
        tool = json.loads(tool_json)
    except ValueError:
        return None
    presets = (tool.get("start-values") or {}).get("presets") or []

    def norm(g):
        return (g or "").strip("{} ").lower()

    chosen = None
    if preset_id:
        chosen = next((p for p in presets if norm(p.get("guid")) == norm(preset_id)), None)
    if chosen is None and preset_name:
        named = [p for p in presets if p.get("name") == preset_name]
        chosen = named[0] if len(named) == 1 else None
    if chosen is None:
        return None
    m = FULL_TAG_RE.search(chosen.get("description") or "")
    return float(m["rpm"]) if m else None


def choose_originals(current, stored_original, stored_applied):
    """
    Decide which values are the operation's originals.

    current          {param: [expression, value]} read from the operation now
    stored_original  the same, saved on the first run (or None)
    stored_applied   {param: expression} as the script last left them (or None)

    Returns (originals, rebaselined). If someone edited the operation after the
    script last ran, their edit is the new intent and becomes the original.
    """
    if not stored_original:
        return current, False
    now = {k: v[0] for k, v in current.items()}
    if stored_applied is not None and now == stored_applied:
        return stored_original, False
    return current, True


class Plan:
    """What to do to one operation, worked out from its original values."""

    def __init__(self, originals, max_rpm, full_rpm=None, raise_full=False):
        self.originals = originals
        self.max_rpm = max_rpm
        self.full_rpm = full_rpm
        self.skip = None
        self.writes = {}          # param -> expression to write
        self.expected = {}        # param -> expected value (internal units) afterwards
        self.ratio = self.ramp_ratio = 1.0
        self.orig_rpm = self.new_rpm = None

        spindle = originals.get(SPINDLE)
        if spindle is None:
            self.skip = "no spindle speed"
            return
        lit = parse_literal(spindle[0])
        if lit is None:
            self.skip = f"spindle speed is a formula ({spindle[0]}) - not touched"
            return
        rpm, unit = lit
        if unit not in SPINDLE_UNITS:
            self.skip = f"spindle speed unit '{unit}' not understood"
            return
        if rpm <= 0:
            self.skip = "spindle speed is zero"
            return
        if not max_rpm or max_rpm <= 0:
            self.skip = "no max rpm for this setup"
            return

        self.orig_rpm = rpm
        target = rpm
        if raise_full and full_rpm:
            target = max(target, full_rpm)
        target = min(target, max_rpm)
        self.new_rpm = target
        self.ratio = target / rpm

        ramp = originals.get(RAMP_SPINDLE)
        ramp_lit = parse_literal(ramp[0]) if ramp else None
        if ramp_lit and ramp_lit[0] > 0 and ramp_lit[1] in SPINDLE_UNITS:
            new_ramp = min(ramp_lit[0] * self.ratio, max_rpm)
            self.ramp_ratio = new_ramp / ramp_lit[0]
        else:
            self.ramp_ratio = self.ratio

        for name, (expr, value) in originals.items():
            r = self.ramp_ratio if name in (RAMP_SPINDLE,) + SCALE_RAMP else self.ratio
            lit_expr = parse_literal(expr)
            if name in SCALE_RAMP and lit_expr is None and "tool_feedCutting" in expr:
                # A ramp feed written as a formula of the cutting feed (some
                # libraries do this) follows the main spindle ratio.
                r = self.ratio
            if name in INVARIANT:
                r = 1.0
            if value is not None:
                self.expected[name] = value * r
            if name not in TRACKED:
                continue
            lit = parse_literal(expr)
            # A literal is rewritten scaled, in its own unit; a formula gets its
            # original expression back and is left to follow the spindle speed.
            self.writes[name] = format_literal(lit[0] * r, lit[1]) if lit else expr

    @property
    def changes(self):
        return self.skip is None and not (math.isclose(self.ratio, 1.0, rel_tol=1e-9)
                                          and math.isclose(self.ramp_ratio, 1.0, rel_tol=1e-9))

    def write_order(self):
        """Spindle speeds first, so formula-linked feeds settle before the rest."""
        first = [n for n in (SPINDLE, RAMP_SPINDLE) if n in self.writes]
        return first + [n for n in self.writes if n not in first]

    def verify(self, after):
        """after: {param: value}. Returns a list of mismatches (empty = good)."""
        bad = []
        for name, want in self.expected.items():
            got = after.get(name)
            if got is None:
                continue
            if not math.isclose(got, want, rel_tol=VERIFY_REL_TOL, abs_tol=1e-12):
                bad.append(f"{name}: {got:.6g}, expected {want:.6g}")
        return bad


def machine_limit(spindle_maxes):
    """Lowest positive spindle maximum on a machine (conservative on multi-spindle)."""
    vals = [v for v in spindle_maxes if v and v > 0]
    return min(vals) if vals else None
