"""
Spindle Limit - Autodesk Fusion add-in (Manufacture > Manage > Spindle Limit).

Fits speeds and feeds to a machine's spindle, either in the open CAM document
(each setup's machine) or in one or more tool libraries (a machine you pick, or
a value you enter). For every milling operation or tool preset it caps the rpm
and scales every feedrate by the same ratio, so the chip load stays exactly as
programmed. Optionally it raises tools whose presets carry a full-speed tag back
toward that speed on machines faster than the library's cap.

The original values are saved on each operation or preset the first time it
changes, so the script can be re-run for a different machine (speeds go down or
back up) and "Restore" puts everything back. In a document the whole run is one
undo step; library edits are saved straight to the library and are undone with
Restore.

The arithmetic is in spindle_limit_core.py.
"""
import csv
import datetime
import json
import os
import sys
import traceback

import adsk.cam
import adsk.core

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import spindle_limit_core as core  # noqa: E402

CMD_ID = "SpindleLimitCmd"
TITLE = "Spindle Limit"
TOOLTIP = ("Fit speeds and feeds to a machine's spindle: cap the rpm and scale the feeds "
           "by the same ratio, so the chip load is unchanged.")
WORKSPACE_ID = "CAMEnvironment"         # Manufacture
PANEL_ID = "CAMManagePanel"             # Manufacture > Manage (next to Tool Library)
FALLBACK_PANEL_ID = "SolidScriptsAddinsPanel"
DIALOG_WIDTH, DIALOG_HEIGHT, DIALOG_MIN_HEIGHT = 460, 440, 300
ACTION_APPLY = "Apply spindle limit"
ACTION_RESTORE = "Restore original speeds and feeds"
TARGET_DOC = "Open CAM document"
TARGET_LIBS = "Tool libraries"
SOURCE_MACHINE = "Each setup's machine (value below if it has none)"
SOURCE_FIXED = "The value below, for every setup"
MACHINE_ENTER = "Enter value below"
TOOL_DEFAULT = "(tool default)"
PREVIEW_LINES = 30

# Library locations searched for tool libraries and machines. The Fusion and
# online-sample locations are read-only, so they are left out.
_LOCATIONS = (
    ("Local", adsk.cam.LibraryLocations.LocalLibraryLocation),
    ("Cloud", adsk.cam.LibraryLocations.CloudLibraryLocation),
    ("Network", adsk.cam.LibraryLocations.NetworkLibraryLocation),
    ("Hub", adsk.cam.LibraryLocations.HubLibraryLocation),
)

_app = adsk.core.Application.get()
_ui = _app.userInterface
_handlers = []              # add-in lifetime (command created)
_cmd_handlers = []          # one open dialog
_selected_ops = set()       # operation ids selected when the dialog opened
_libraries = {}             # dialog label -> tool library URL
_machines = {}              # dialog label -> adsk.cam.Machine


# ---------------------------------------------------------------- Fusion reads

def get_cam():
    doc = _app.activeDocument
    if doc is None:
        return None
    try:
        prod = doc.products.itemByProductType("CAMProductType")
    except Exception:
        return None
    return adsk.cam.CAM.cast(prod) if prod else None


def library_manager():
    return adsk.cam.CAMManager.get().libraryManager


def machine_name(machine):
    return " ".join(x for x in (machine.vendor, machine.model) if x) or machine.description


def machine_max(machine):
    """(max rpm, machine name) from a machine's kinematics, or (None, reason)."""
    name = machine_name(machine)
    maxes, seen, stack = [], set(), []
    try:
        parts = machine.kinematics.parts
        stack = [parts.item(i) for i in range(parts.count)]
    except Exception:
        return None, f"{name}: kinematics not readable"
    while stack:
        part = stack.pop()
        try:
            if part.id in seen:
                continue
            seen.add(part.id)
            sp = part.spindle
            if sp is not None:
                maxes.append(sp.maxSpeed)
            kids = part.children
            stack.extend(kids.item(i) for i in range(kids.count))
        except Exception:
            continue
    limit = core.machine_limit(maxes)
    return (limit, name) if limit else (None, f"{name}: no spindle max speed set")


def setup_machine_max(setup):
    """(max rpm, machine name) from the setup's machine, or (None, reason)."""
    try:
        machine = setup.machine
    except Exception:
        machine = None
    if machine is None:
        return None, "no machine assigned"
    return machine_max(machine)


def _unique(label, taken):
    out, n = label, 2
    while out in taken:
        out, n = f"{label} ({n})", n + 1
    return out


def _walk_folders(lib, url, path):
    """Yield (folder url, label path) for url and every folder below it."""
    yield url, path
    try:
        kids = lib.childFolderURLs(url)
    except Exception:
        kids = []
    for k in kids:
        yield from _walk_folders(lib, k, path + [k.leafName])


def list_tool_libraries():
    """{label: URL} for every tool library in the writable locations."""
    out = {}
    try:
        lib = library_manager().toolLibraries
    except Exception:
        return out
    for loc_name, loc in _LOCATIONS:
        try:
            root = lib.urlByLocation(loc)
        except Exception:
            continue
        if root is None:
            continue
        for folder, path in _walk_folders(lib, root, [loc_name]):
            try:
                assets = lib.childAssetURLs(folder)
            except Exception:
                continue
            for a in assets:
                leaf = a.leafName
                if leaf.lower().endswith(".json"):
                    leaf = leaf[:-5]
                out[_unique(" / ".join(path + [leaf]), out)] = a
    return out


def list_machines():
    """{label: Machine} for every machine in the writable machine-library locations."""
    out = {}
    try:
        lib = library_manager().machineLibrary
    except Exception:
        return out
    for loc_name, loc in _LOCATIONS:
        try:
            root = lib.urlByLocation(loc)
        except Exception:
            continue
        if root is None:
            continue
        for folder, path in _walk_folders(lib, root, [loc_name]):
            try:
                machines = lib.childMachines(folder)
            except Exception:
                continue
            for m in machines:
                try:
                    label = " / ".join(path + [machine_name(m)])
                except Exception:
                    continue
                out[_unique(label, out)] = m
    return out


def read_params(obj, names):
    """{name: [expression, value]} for the parameters an operation, tool or preset has."""
    out = {}
    params = obj.parameters
    for name in names:
        try:
            p = params.itemByName(name)
        except Exception:
            p = None
        if p is None:
            continue
        try:
            value = p.value.value
            value = float(value) if isinstance(value, (int, float)) else None
        except Exception:
            value = None
        if name in core.TRACKED and not p.isEditable:
            continue
        out[name] = [p.expression, value]
    return out


def read_attr(obj, name):
    a = obj.attributes.itemByName(core.ATTR_GROUP, name)
    if a is None:
        return None
    try:
        return json.loads(a.value)
    except ValueError:
        return None


def write_attr(obj, name, value):
    obj.attributes.add(core.ATTR_GROUP, name, json.dumps(value))


def clear_attrs(obj):
    for name in (core.ATTR_ORIGINAL, core.ATTR_APPLIED, core.ATTR_INFO):
        a = obj.attributes.itemByName(core.ATTR_GROUP, name)
        if a is not None:
            a.deleteMe()


def write_expressions(obj, writes, order):
    params = obj.parameters
    for name in order:
        params.itemByName(name).expression = writes[name]


def operations_in_scope(cam, selected_only):
    for i in range(cam.setups.count):
        setup = cam.setups.item(i)
        ops = setup.allOperations
        for j in range(ops.count):
            op = adsk.cam.Operation.cast(ops.item(j))
            if op is None:
                continue
            if selected_only and op.operationId not in _selected_ops:
                continue
            yield setup, op


def capture_selection():
    ids = set()
    sel = _ui.activeSelections
    for i in range(sel.count):
        ent = sel.item(i).entity
        op = adsk.cam.Operation.cast(ent)
        if op:
            ids.add(op.operationId)
            continue
        container = adsk.cam.Setup.cast(ent) or adsk.cam.CAMFolder.cast(ent)
        if container:
            ops = container.allOperations
            for j in range(ops.count):
                o = adsk.cam.Operation.cast(ops.item(j))
                if o:
                    ids.add(o.operationId)
    return ids


# ---------------------------------------------------------------- the run

class Row:
    """One operation, tool or preset: what it is, where it lives, and the plan for it."""

    def __init__(self, target, where, name, limit_txt=""):
        self.target, self.where, self.name, self.limit_txt = target, where, name, limit_txt
        self.plan = None
        self.note = ""
        self.result = ""
        self.originals = None
        self.rebaselined = False
        # Library mode only.
        self.lib = None             # LibEntry
        self.tool = None
        self.tool_index = None
        self.preset_index = None    # None = the tool's own (default) values


class LibEntry:
    def __init__(self, label, url, lib):
        self.label, self.url, self.lib = label, url, lib


def plan_row(row, opts, max_rpm, full_rpm_fn):
    """Read row.target and fill in row.plan / row.originals / row.note."""
    obj = row.target
    current = read_params(obj, core.TRACKED + core.INVARIANT)
    stored_orig = read_attr(obj, core.ATTR_ORIGINAL)
    stored_applied = read_attr(obj, core.ATTR_APPLIED)

    if opts["action"] == ACTION_RESTORE:
        if not stored_orig:
            row.note = "never changed by this script"
            return
        row.originals = stored_orig
        now = {k: v[0] for k, v in current.items()}
        if stored_applied is not None and now != stored_applied:
            row.note = "edited since the script ran - restoring would undo that edit"
        return

    originals, row.rebaselined = core.choose_originals(current, stored_orig, stored_applied)
    row.originals = originals
    full = None
    if opts["raise_full"]:
        try:
            full = full_rpm_fn()
        except Exception:
            full = None
    row.plan = core.Plan(originals, max_rpm, full, opts["raise_full"])
    if row.plan.skip:
        row.note = row.plan.skip
    elif row.rebaselined:
        row.note = "edited since the last run - current values taken as the originals"


def build_rows(cam, opts):
    rows, limits = [], {}
    for setup, op in operations_in_scope(cam, opts["selected_only"]):
        row = Row(op, setup.name, op.name)
        rows.append(row)
        if setup.operationType != adsk.cam.OperationTypes.MillingOperation:
            row.note = "not a milling setup - skipped"
            continue
        if op.isSuppressed:
            row.note = "suppressed - skipped"
            continue

        if setup.name not in limits:
            if opts["source"] == SOURCE_FIXED:
                limits[setup.name] = (opts["max_rpm"], "entered value")
            else:
                lim, who = setup_machine_max(setup)
                if lim is None:
                    if opts["max_rpm"] > 0:
                        limits[setup.name] = (opts["max_rpm"], f"entered value ({who})")
                    else:
                        limits[setup.name] = (None, who)
                else:
                    limits[setup.name] = (lim, who)
        max_rpm, who = limits[setup.name]
        row.limit_txt = f"{max_rpm:,.0f} rpm ({who})" if max_rpm else who

        def full_fn(op=op):
            return core.full_rpm_from_tool_json(
                op.toolJson, op.toolPresetId, op.toolPreset.name if op.toolPreset else None)
        plan_row(row, opts, max_rpm, full_fn)
    return rows


def library_limit(opts):
    """(max rpm or None, description) for library mode."""
    if opts["machine"] == MACHINE_ENTER:
        return opts["max_rpm"], "entered value"
    machine = _machines.get(opts["machine"])
    if machine is None:
        return None, f"machine '{opts['machine']}' not found"
    return machine_max(machine)


def build_library_rows(opts, max_rpm, who):
    rows, libs = [], []
    tool_libs = library_manager().toolLibraries
    limit_txt = f"{max_rpm:,.0f} rpm ({who})" if max_rpm else who
    for label, url in opts["libraries"]:
        try:
            lib = tool_libs.toolLibraryAtURL(url)
        except Exception:
            lib = None
        if lib is None:
            row = Row(None, label, "", limit_txt)
            row.note = "library could not be opened - skipped"
            rows.append(row)
            continue
        entry = LibEntry(label, url, lib)
        libs.append(entry)
        for i in range(lib.count):
            tool = lib.item(i)
            if adsk.cam.TurningTool.cast(tool):
                continue
            try:
                desc = tool.description or f"tool {i + 1}"
            except Exception:
                desc = f"tool {i + 1}"
            where = f"{label} / {desc}"
            json_cache = []

            def tool_json(tool=tool, cache=json_cache):
                if not cache:
                    cache.append(tool.toJson())
                return cache[0]

            targets = [(None, tool, TOOL_DEFAULT)]
            presets = tool.presets
            targets += [(j, presets.item(j), presets.item(j).name) for j in range(presets.count)]
            for j, obj, name in targets:
                try:
                    if obj.parameters.itemByName(core.SPINDLE) is None:
                        continue
                except Exception:
                    continue
                row = Row(obj, where, name, limit_txt)
                row.lib, row.tool, row.tool_index, row.preset_index = entry, tool, i, j

                if j is None:
                    def full_fn():
                        return None
                else:
                    def full_fn(obj=obj, tool_json=tool_json):
                        return core.full_rpm_from_tool_json(tool_json(), obj.id, obj.name)
                plan_row(row, opts, max_rpm, full_fn)
                rows.append(row)
    return rows, libs


def describe(row, restore):
    name = f"{row.where} / {row.name}" if row.name else row.where
    if restore:
        if row.originals:
            o = row.originals.get(core.SPINDLE, ["?"])[0]
            return f"{name}: restore to {o}" + (f"  [{row.note}]" if row.note else "")
        return f"{name}: {row.note}"
    p = row.plan
    if p is None or p.skip:
        return f"{name}: {row.note}"
    if not p.changes:
        return f"{name}: no change ({p.orig_rpm:,.0f} rpm within {row.limit_txt})"
    how = "raised" if p.ratio > 1 else "capped"
    full = f", tagged full {p.full_rpm:,.0f}" if p.full_rpm else ""
    return (f"{name}: {p.orig_rpm:,.0f} -> {p.new_rpm:,.0f} rpm, feeds x{p.ratio:.3f} "
            f"({how}; limit {row.limit_txt}{full})" + (f"  [{row.note}]" if row.note else ""))


def _restore_order(writes):
    first = [n for n in (core.SPINDLE, core.RAMP_SPINDLE) if n in writes]
    return first + [n for n in writes if n not in first]


def _write_originals(obj, originals):
    orig = {k: v[0] for k, v in originals.items() if k in core.TRACKED}
    write_expressions(obj, orig, _restore_order(orig))


def apply_row(row):
    obj, p = row.target, row.plan
    try:
        write_expressions(obj, p.writes, p.write_order())
        after = {k: v[1] for k, v in read_params(obj, core.TRACKED + core.INVARIANT).items()}
        bad = p.verify(after)
        if bad:
            _write_originals(obj, row.originals)
            row.result = "FAILED, left unchanged: " + "; ".join(bad)
            return False
        if not read_attr(obj, core.ATTR_ORIGINAL) or row.rebaselined:
            write_attr(obj, core.ATTR_ORIGINAL, row.originals)
        write_attr(obj, core.ATTR_APPLIED,
                   {k: v[0] for k, v in read_params(obj, core.TRACKED + core.INVARIANT).items()})
        write_attr(obj, core.ATTR_INFO, {
            "when": datetime.datetime.now().isoformat(timespec="seconds"),
            "limit": row.limit_txt, "orig_rpm": p.orig_rpm, "new_rpm": p.new_rpm,
            "ratio": p.ratio, "full_rpm": p.full_rpm})
        row.result = "changed"
        return True
    except Exception as e:
        row.result = f"FAILED: {e}"
        try:        # put back whatever was half-written
            _write_originals(obj, row.originals)
            row.result += " (left unchanged)"
        except Exception:
            row.result += " (MAY BE PARTLY CHANGED - use Undo)"
        return False


def restore_row(row):
    try:
        _write_originals(row.target, row.originals)
        clear_attrs(row.target)
        row.result = "restored"
        return True
    except Exception as e:
        row.result = f"FAILED: {e}"
        return False


# ---------------------------------------------------------------- saving libraries

def _row_in(lib, row):
    """The tool or preset matching row in a (freshly loaded) library, or None."""
    if row.tool_index >= lib.count:
        return None
    tool = lib.item(row.tool_index)
    if row.preset_index is None:
        return tool
    presets = tool.presets
    return presets.item(row.preset_index) if row.preset_index < presets.count else None


def _save_library(tool_libs, entry, rows):
    tools = []
    for r in rows:
        if r.tool not in tools:
            tools.append(r.tool)
    for t in tools:
        entry.lib.updateTool(t)
    if not tool_libs.updateToolLibrary(entry.url, entry.lib):
        raise RuntimeError("Fusion did not save the library")


def save_libraries(libs, done, restore):
    """Save each changed library and check the change stuck. Returns rows that failed."""
    tool_libs = library_manager().toolLibraries
    failed = []
    for entry in libs:
        rows = [r for r in done if r.lib is entry]
        if not rows:
            continue
        try:
            _save_library(tool_libs, entry, rows)
        except Exception as e:
            for r in rows:
                r.result = f"FAILED: library not saved ({e}) - library unchanged"
            failed += rows
            continue

        # Read the library back. If the saved originals did not survive, a re-run
        # would compound the change, so put the originals back.
        try:
            fresh = tool_libs.toolLibraryAtURL(entry.url)
        except Exception:
            fresh = None
        lost = []
        for r in rows:
            obj = _row_in(fresh, r) if fresh is not None else None
            if obj is None:
                lost.append(r)
                continue
            got = read_params(obj, (core.SPINDLE,)).get(core.SPINDLE, [None])[0]
            if restore:
                ok = got == r.originals[core.SPINDLE][0]
            else:
                ok = got == r.plan.writes.get(core.SPINDLE) and \
                    read_attr(obj, core.ATTR_ORIGINAL) is not None
            if not ok:
                lost.append(r)
        if not lost:
            continue
        if restore:
            for r in lost:
                r.result = "FAILED: not found restored after saving - check the library"
            failed += lost
            continue
        for r in rows:
            try:
                _write_originals(r.target, r.originals)
                clear_attrs(r.target)
            except Exception:
                pass
        try:
            _save_library(tool_libs, entry, rows)
            note = "left unchanged"
        except Exception:
            note = "LIBRARY MAY BE CHANGED - check it"
        for r in rows:
            r.result = f"FAILED: preset attributes not saved by Fusion ({note})"
        failed += rows
    return failed


# ---------------------------------------------------------------- report and run

def write_report(rows, opts):
    folder = os.path.join(os.path.expanduser("~"), "Documents", "Spindle Limit reports")
    os.makedirs(folder, exist_ok=True)
    if opts["target"] == TARGET_LIBS:
        base = "Tool libraries"
    else:
        base = (_app.activeDocument.name or "document").replace("/", "-")
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    path = os.path.join(folder, f"{base} {stamp}.csv")
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["location", "item", "limit", "original rpm", "new rpm", "feed ratio",
                    "tagged full rpm", "note", "result"])
        for r in rows:
            p = r.plan
            w.writerow([r.where, r.name, r.limit_txt,
                        p.orig_rpm if p else "", p.new_rpm if p else "",
                        f"{p.ratio:.6f}" if p and not p.skip else "",
                        p.full_rpm if p and p.full_rpm else "", r.note, r.result])
    return path


def run_tool(opts):
    restore = opts["action"] == ACTION_RESTORE
    libs_mode = opts["target"] == TARGET_LIBS
    cam, libs = None, []
    if libs_mode:
        max_rpm, who = (None, "") if restore else library_limit(opts)
        if not restore and not max_rpm:
            _ui.messageBox(f"No max rpm: {who}.", TITLE)
            return
        rows, libs = build_library_rows(opts, max_rpm, who)
        noun = "tools/presets"
    else:
        cam = get_cam()
        if cam is None:
            _ui.messageBox("Open a document and switch to the Manufacture workspace first.", TITLE)
            return
        rows = build_rows(cam, opts)
        noun = "operations"

    if restore:
        todo = [r for r in rows if r.originals]
    else:
        todo = [r for r in rows if r.plan and r.plan.changes]

    lines = [describe(r, restore) for r in rows]
    shown = [describe(r, restore) for r in todo] or lines
    head = (f"{len(todo)} of {len(rows)} {noun} would be "
            f"{'restored' if restore else 'changed'}.\n\n")
    body = "\n".join(shown[:PREVIEW_LINES])
    if len(shown) > PREVIEW_LINES:
        body += f"\n... and {len(shown) - PREVIEW_LINES} more (all in the report)."

    if not todo:
        path = write_report(rows, opts)
        _ui.messageBox(head + "\n".join(lines[:PREVIEW_LINES]) + f"\n\nReport: {path}", TITLE)
        return
    warn = ("\n\nThe libraries are saved straight away. This cannot be undone with "
            "Undo; use Restore." if libs_mode else "")
    answer = _ui.messageBox(head + body + warn + "\n\nApply?", TITLE,
                            adsk.core.MessageBoxButtonTypes.YesNoButtonType,
                            adsk.core.MessageBoxIconTypes.QuestionIconType)
    if answer != adsk.core.DialogResults.DialogYes:
        return

    done = [r for r in todo if (restore_row(r) if restore else apply_row(r))]
    if libs_mode:
        lost = save_libraries(libs, done, restore)
        done = [r for r in done if r not in lost]
    failed = [r for r in todo if r not in done]

    if not libs_mode and opts["regenerate"] and done:
        coll = adsk.core.ObjectCollection.create()
        for r in done:
            coll.add(r.target)
        cam.generateToolpath(coll)

    path = write_report(rows, opts)
    msg = f"{len(done)} {noun} {'restored' if restore else 'changed'}."
    if failed:
        msg += f"\n{len(failed)} FAILED:\n" + "\n".join(
            f"  {r.where} / {r.name}: {r.result}" for r in failed[:15])
    if libs_mode:
        if done:
            msg += ("\n\nThe libraries are saved. Documents that already use these tools keep "
                    "their own copies until you update them from the library.")
        msg += f"\n\nReport: {path}\nUse Restore to put the libraries back."
    else:
        if done and not opts["regenerate"]:
            msg += "\n\nThe changed toolpaths need regenerating before you post."
        msg += f"\n\nReport: {path}\nUndo (Cmd/Ctrl+Z) reverses the whole run."
    _ui.messageBox(msg, TITLE)


# ---------------------------------------------------------------- the dialog

def update_visibility(inputs):
    restore = inputs.itemById("action").selectedItem.name == ACTION_RESTORE
    libs_mode = inputs.itemById("target").selectedItem.name == TARGET_LIBS
    machine = inputs.itemById("machine").selectedItem
    enter = machine is None or machine.name == MACHINE_ENTER

    inputs.itemById("libraries").isVisible = libs_mode
    inputs.itemById("machine").isVisible = libs_mode and not restore
    inputs.itemById("source").isVisible = not libs_mode and not restore
    inputs.itemById("hint").isVisible = not libs_mode and not restore
    inputs.itemById("max_rpm").isVisible = not restore and (not libs_mode or enter)
    inputs.itemById("raise_full").isVisible = not restore
    inputs.itemById("selected_only").isVisible = not libs_mode
    inputs.itemById("regenerate").isVisible = not libs_mode


def _tip(inp, text):
    inp.tooltip = text
    return inp


class CreatedHandler(adsk.core.CommandCreatedEventHandler):
    def notify(self, args):
        global _libraries, _machines, _selected_ops
        try:
            cmd = args.command
            cmd.isExecutedWhenPreEmpted = False
            # Fusion's label column is narrow at the default width; widen the dialog
            # and keep labels short (full explanations are in the tooltips).
            # Sizing is cosmetic, so never let it stop the dialog opening.
            # (Fusion rejects a height of 0.)
            try:
                cmd.setDialogMinimumSize(DIALOG_WIDTH, DIALOG_MIN_HEIGHT)
                cmd.setDialogInitialSize(DIALOG_WIDTH, DIALOG_HEIGHT)
            except Exception:
                pass
            inputs = cmd.commandInputs
            _selected_ops = capture_selection()
            _libraries = list_tool_libraries()
            _machines = list_machines()
            have_doc = get_cam() is not None

            target = inputs.addDropDownCommandInput(
                "target", "Run on", adsk.core.DropDownStyles.TextListDropDownStyle)
            target.listItems.add(TARGET_DOC, have_doc)
            target.listItems.add(TARGET_LIBS, not have_doc)
            _tip(target, "Fit the operations in the open CAM document, or the presets in "
                         "one or more tool libraries.")

            action = inputs.addDropDownCommandInput(
                "action", "Action", adsk.core.DropDownStyles.TextListDropDownStyle)
            action.listItems.add(ACTION_APPLY, True)
            action.listItems.add(ACTION_RESTORE, False)

            libs = inputs.addDropDownCommandInput(
                "libraries", "Libraries", adsk.core.DropDownStyles.CheckBoxDropDownStyle)
            for label in _libraries:
                libs.listItems.add(label, False)
            _tip(libs, f"Tick one or more tool libraries ({len(_libraries)} found). "
                       "They are changed in place; use Restore to put them back.")

            mach = inputs.addDropDownCommandInput(
                "machine", "Machine", adsk.core.DropDownStyles.TextListDropDownStyle)
            mach.listItems.add(MACHINE_ENTER, True)
            for label in _machines:
                mach.listItems.add(label, False)
            _tip(mach, "The machine whose spindle max speed is the limit, or enter a value.")

            src = inputs.addDropDownCommandInput(
                "source", "Limit from", adsk.core.DropDownStyles.TextListDropDownStyle)
            src.listItems.add(SOURCE_MACHINE, True)
            src.listItems.add(SOURCE_FIXED, False)
            _tip(src, "Where the max rpm comes from: each setup's machine, or the value "
                      "below for every setup.")

            _tip(inputs.addFloatSpinnerCommandInput("max_rpm", "Max rpm", "", 0, 200000, 500, 0),
                 "Spindle limit in rpm.")
            inputs.addTextBoxCommandInput(
                "hint", "", "Max rpm 0 = skip setups with no machine.", 1, True)

            _tip(inputs.addBoolValueInput("raise_full", "Raise tagged", True, "", False),
                 "Raise tagged tools toward full speed: presets whose description has a "
                 "[FULL rpm=... sfm=...] tag go up to min(tagged rpm, machine max).")
            n_sel = len(_selected_ops)
            sel = _tip(inputs.addBoolValueInput("selected_only", "Selected only",
                                                True, "", False),
                       f"Only the operations selected in the browser ({n_sel}).")
            sel.isEnabled = bool(_selected_ops)
            _tip(inputs.addBoolValueInput("regenerate", "Regenerate", True, "", False),
                 "Regenerate the changed toolpaths after applying.")
            update_visibility(inputs)

            on_exec = ExecuteHandler()
            cmd.execute.add(on_exec)
            on_change = ChangedHandler()
            cmd.inputChanged.add(on_change)
            on_destroy = DestroyHandler()
            cmd.destroy.add(on_destroy)
            _cmd_handlers[:] = [on_exec, on_change, on_destroy]
        except Exception:
            _ui.messageBox("Failed:\n" + traceback.format_exc(), TITLE)


class ChangedHandler(adsk.core.InputChangedEventHandler):
    def notify(self, args):
        try:
            update_visibility(args.inputs)
        except Exception:
            pass


class ExecuteHandler(adsk.core.CommandEventHandler):
    def notify(self, args):
        try:
            i = args.command.commandInputs
            lib_items = i.itemById("libraries").listItems
            machine = i.itemById("machine").selectedItem
            opts = {
                "target": i.itemById("target").selectedItem.name,
                "action": i.itemById("action").selectedItem.name,
                "source": i.itemById("source").selectedItem.name,
                "max_rpm": i.itemById("max_rpm").value,
                "raise_full": i.itemById("raise_full").value,
                "selected_only": i.itemById("selected_only").value,
                "regenerate": i.itemById("regenerate").value,
                "libraries": [(lib_items.item(k).name, _libraries[lib_items.item(k).name])
                              for k in range(lib_items.count) if lib_items.item(k).isSelected],
                "machine": machine.name if machine else MACHINE_ENTER,
            }
            apply_ = opts["action"] == ACTION_APPLY
            if opts["target"] == TARGET_LIBS:
                if not opts["libraries"]:
                    _ui.messageBox("Tick at least one tool library.", TITLE)
                    return
                if apply_ and opts["machine"] == MACHINE_ENTER and opts["max_rpm"] <= 0:
                    _ui.messageBox("Pick a machine or enter a max rpm above 0.", TITLE)
                    return
            elif apply_ and opts["source"] == SOURCE_FIXED and opts["max_rpm"] <= 0:
                _ui.messageBox("Enter a max rpm above 0.", TITLE)
                return
            run_tool(opts)
        except Exception:
            _ui.messageBox("Failed:\n" + traceback.format_exc(), TITLE)


class DestroyHandler(adsk.core.CommandEventHandler):
    def notify(self, args):
        # Add-in: stay loaded. Just drop this dialog's handlers.
        _cmd_handlers.clear()


# ---------------------------------------------------------------- add-in lifecycle

def _panel():
    ws = _ui.workspaces.itemById(WORKSPACE_ID)
    panel = ws.toolbarPanels.itemById(PANEL_ID) if ws else None
    if panel is None:   # fall back to Utilities > Add-Ins
        panel = _ui.allToolbarPanels.itemById(FALLBACK_PANEL_ID)
    return panel


def run(context):
    try:
        old = _ui.commandDefinitions.itemById(CMD_ID)
        if old:
            old.deleteMe()
        cmd_def = _ui.commandDefinitions.addButtonDefinition(
            CMD_ID, TITLE, TOOLTIP, os.path.join(HERE, "resources"))
        on_created = CreatedHandler()
        cmd_def.commandCreated.add(on_created)
        _handlers.append(on_created)

        panel = _panel()
        if panel is not None:
            ctrl = panel.controls.itemById(CMD_ID)
            if ctrl:
                ctrl.deleteMe()
            ctrl = panel.controls.addCommand(cmd_def)
            ctrl.isPromoted = True
    except Exception:
        _ui.messageBox("Failed:\n" + traceback.format_exc(), TITLE)


def stop(context):
    try:
        for panel_id in (PANEL_ID, FALLBACK_PANEL_ID):
            panel = _ui.allToolbarPanels.itemById(panel_id)
            ctrl = panel.controls.itemById(CMD_ID) if panel else None
            if ctrl:
                ctrl.deleteMe()
        cmd_def = _ui.commandDefinitions.itemById(CMD_ID)
        if cmd_def:
            cmd_def.deleteMe()
    except Exception:
        pass
    _handlers.clear()
    _cmd_handlers.clear()
