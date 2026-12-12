"""Run with:  python3 -m unittest test_spindle_limit_core   (no Fusion needed)."""
import json
import math
import unittest

import spindle_limit_core as core


def op(rpm="15000 rpm", feed="36 in/min", entry="tool_feedCutting * 0.8", ramp_rpm=None,
       fz="0.0006 in", values=None):
    """Originals the way the Fusion layer reads them: {name: [expr, value]}."""
    v = values or {}
    o = {
        core.SPINDLE: [rpm, v.get("n", 15000.0)],
        "tool_feedCutting": [feed, v.get("f", 36.0)],
        "tool_feedEntry": [entry, v.get("e", 28.8)],
        "tool_feedRamp": ["36 in/min", 36.0],
        "tool_surfaceSpeed": ["491 ft/min", 491.0],
        "tool_feedPerTooth": [fz, 0.0006],
    }
    if ramp_rpm:
        o[core.RAMP_SPINDLE] = [ramp_rpm, float(ramp_rpm.split()[0])]
    return o


class Literals(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(core.parse_literal("36 in/min"), (36.0, "in/min"))
        self.assertEqual(core.parse_literal("15000"), (15000.0, ""))
        self.assertEqual(core.parse_literal(" 1.5e3 rpm "), (1500.0, "rpm"))
        self.assertEqual(core.parse_literal(".5 mmpm"), (0.5, "mmpm"))
        self.assertIsNone(core.parse_literal("tool_feedCutting * 0.8"))
        self.assertIsNone(core.parse_literal("tool_feedCutting"))
        self.assertIsNone(core.parse_literal("2 * 3 rpm"))
        self.assertIsNone(core.parse_literal(""))

    def test_format_roundtrip(self):
        self.assertEqual(core.format_literal(24.0, "in/min"), "24 in/min")
        self.assertEqual(core.parse_literal(core.format_literal(27.501974, "ipm"))[0], 27.501974)


class Capping(unittest.TestCase):
    def test_caps_and_scales_feeds_keeps_chip_load(self):
        p = core.Plan(op(), 10000)
        self.assertTrue(p.changes)
        self.assertAlmostEqual(p.ratio, 10000 / 15000)
        self.assertEqual(p.writes[core.SPINDLE], "10000 rpm")
        self.assertEqual(p.writes["tool_feedCutting"], "24 in/min")
        self.assertEqual(p.writes["tool_feedRamp"], "24 in/min")
        self.assertEqual(p.writes["tool_surfaceSpeed"], core.format_literal(491 * 2 / 3, "ft/min"))
        # A formula is written back unchanged and expected to follow.
        self.assertEqual(p.writes["tool_feedEntry"], "tool_feedCutting * 0.8")
        self.assertAlmostEqual(p.expected["tool_feedEntry"], 28.8 * 2 / 3)
        # Chip load: never written, expected unchanged.
        self.assertNotIn("tool_feedPerTooth", p.writes)
        self.assertEqual(p.expected["tool_feedPerTooth"], 0.0006)
        self.assertEqual(p.write_order()[0], core.SPINDLE)

    def test_under_limit_no_change(self):
        p = core.Plan(op(rpm="8000 rpm", values={"n": 8000.0}), 10000)
        self.assertFalse(p.changes)

    def test_never_raises_without_flag(self):
        p = core.Plan(op(), 30000, full_rpm=20000)
        self.assertFalse(p.changes)

    def test_ramp_spindle_capped_independently(self):
        p = core.Plan(op(ramp_rpm="12000 rpm"), 10000)
        self.assertAlmostEqual(p.ratio, 2 / 3)
        # 12000 x 2/3 = 8000, under the cap: ramp follows the main ratio.
        self.assertEqual(p.writes[core.RAMP_SPINDLE], "8000 rpm")
        p = core.Plan(op(rpm="9000 rpm", ramp_rpm="14000 rpm", values={"n": 9000.0}), 10000)
        self.assertEqual(p.ratio, 1.0)
        self.assertEqual(p.writes[core.RAMP_SPINDLE], "10000 rpm")
        self.assertAlmostEqual(p.ramp_ratio, 10000 / 14000)
        self.assertEqual(p.writes["tool_feedRamp"], core.format_literal(36 * 10000 / 14000, "in/min"))
        self.assertTrue(p.changes)

    def test_ramp_feed_formula_follows_cutting_feed(self):
        o = op(rpm="9000 rpm", ramp_rpm="14000 rpm", values={"n": 9000.0})
        o["tool_feedRamp"] = ["tool_feedCutting", 36.0]
        o["tool_feedPlunge"] = ["tool_feedCutting", 36.0]
        p = core.Plan(o, 10000)
        self.assertEqual(p.writes["tool_feedRamp"], "tool_feedCutting")
        self.assertEqual(p.expected["tool_feedRamp"], 36.0)      # main ratio is 1
        p = core.Plan(op(), 10000)
        o = op()
        o["tool_feedRamp"] = ["tool_feedCutting", 36.0]
        self.assertAlmostEqual(core.Plan(o, 10000).expected["tool_feedRamp"], 24.0)

    def test_skips(self):
        self.assertIn("formula", core.Plan(op(rpm="tool_x * 2"), 10000).skip)
        self.assertIn("unit", core.Plan(op(rpm="100 rad/s"), 10000).skip)
        self.assertIn("max rpm", core.Plan(op(), None).skip)
        self.assertIn("zero", core.Plan(op(rpm="0 rpm"), 10000).skip)
        self.assertIn("no spindle", core.Plan({}, 10000).skip)


class Raising(unittest.TestCase):
    def test_raise_to_full_within_machine(self):
        p = core.Plan(op(), 20000, full_rpm=16807.0, raise_full=True)
        self.assertAlmostEqual(p.new_rpm, 16807.0)
        self.assertAlmostEqual(p.ratio, 16807 / 15000)

    def test_raise_capped_by_machine(self):
        p = core.Plan(op(), 16000, full_rpm=16807.0, raise_full=True)
        self.assertEqual(p.new_rpm, 16000)

    def test_raise_never_lowers_below_original(self):
        p = core.Plan(op(), 20000, full_rpm=12000.0, raise_full=True)
        self.assertFalse(p.changes)

    def test_no_tag_means_cap_only(self):
        p = core.Plan(op(), 20000, full_rpm=None, raise_full=True)
        self.assertFalse(p.changes)


class Verify(unittest.TestCase):
    def test_pass_and_fail(self):
        p = core.Plan(op(), 10000)
        good = dict(p.expected)
        self.assertEqual(p.verify(good), [])
        bad = dict(good, tool_feedPerTooth=0.0004)
        self.assertEqual(len(p.verify(bad)), 1)
        missing = {k: v for k, v in good.items() if k != "tool_feedEntry"}
        self.assertEqual(p.verify(missing), [])


class Originals(unittest.TestCase):
    def test_first_run(self):
        cur = op()
        self.assertEqual(core.choose_originals(cur, None, None), (cur, False))

    def test_rerun_uses_stored(self):
        stored, cur = op(), op(rpm="10000 rpm", feed="24 in/min")
        applied = {k: v[0] for k, v in cur.items()}
        self.assertEqual(core.choose_originals(cur, stored, applied), (stored, False))

    def test_rerun_on_faster_machine_restores_up(self):
        stored = op()
        p = core.Plan(stored, 20000)                       # originals, not the 10k values
        self.assertFalse(p.changes)
        self.assertEqual(p.writes[core.SPINDLE], "15000 rpm")

    def test_user_edit_rebaselines(self):
        stored = op()
        applied = {k: v[0] for k, v in op(rpm="10000 rpm", feed="24 in/min").items()}
        cur = op(rpm="9000 rpm", feed="20 in/min")
        self.assertEqual(core.choose_originals(cur, stored, applied), (cur, True))


class ToolJson(unittest.TestCase):
    TOOL = json.dumps({"start-values": {"presets": [
        {"guid": "aaa-111", "name": "Steel - Roughing",
         "description": "blah. [FULL rpm=16807.4 sfm=550]"},
        {"guid": "bbb-222", "name": "Steel - Finishing", "description": "no tag"},
        {"guid": "ccc-333", "name": "Alu - Roughing",
         "description": "prefixed. [ACME-FULL rpm=20000 sfm=900]"},
    ]}})

    def test_prefixed_tag(self):
        self.assertEqual(core.full_rpm_from_tool_json(self.TOOL, "ccc-333"), 20000.0)

    def test_by_guid_case_and_braces(self):
        self.assertEqual(core.full_rpm_from_tool_json(self.TOOL, "{AAA-111}"), 16807.4)

    def test_by_name_fallback(self):
        self.assertEqual(core.full_rpm_from_tool_json(self.TOOL, "zzz", "Steel - Roughing"),
                         16807.4)

    def test_missing(self):
        self.assertIsNone(core.full_rpm_from_tool_json(self.TOOL, "bbb-222"))
        self.assertIsNone(core.full_rpm_from_tool_json(self.TOOL, None, None))
        self.assertIsNone(core.full_rpm_from_tool_json("not json", "aaa-111"))
        self.assertIsNone(core.full_rpm_from_tool_json(None))


class Machine(unittest.TestCase):
    def test_limit(self):
        self.assertEqual(core.machine_limit([12000, 0, None, 8000]), 8000)
        self.assertIsNone(core.machine_limit([0, None]))


if __name__ == "__main__":
    unittest.main()
