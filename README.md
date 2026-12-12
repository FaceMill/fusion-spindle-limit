# fusion-spindle-limit

**Spindle Limit**, an Autodesk Fusion add-in.

Fits the speeds and feeds in a CAM document to the machine it will run on. The
tool libraries stay as they are: one library, any machine.

## What it does

For every milling operation, it limits the rpm and scales the feeds by the same ratio:

```
new rpm  = min(original rpm, machine max rpm)
ratio    = new rpm / original rpm
feeds    x ratio      cutting, lead-in, lead-out, plunge, ramp, transition
surface speed x ratio
feed per tooth / per rev   unchanged   <- the chip load is preserved
```

Without the scaling, a control that caps rpm but keeps the programmed feedrate would
multiply the chip load. With it, the tool cuts at its programmed chip load, just more
slowly.

**Max rpm** comes from each setup's machine (Machine Library -> spindle max speed). If a
setup has no machine, the script uses the number in the dialog. Choose *"The value below,
for every setup"* to override every setup.

**Raise tagged tools toward full speed** (off by default). Some libraries are built with
speeds capped below what the tool maker recommends. If a preset's description contains a
full-speed tag holding the uncapped figure, e.g. `[FULL rpm=16806.8124 sfm=550]` (a prefix
such as `[ACME-FULL rpm=… sfm=…]` is also accepted), then with this on an operation using
that preset goes up to `min(tagged full rpm, machine max)`, with the feeds scaled up to
match. It never goes above the tagged figure, and never drops an operation below its
programmed rpm except to meet the machine limit. Presets without a tag are only ever capped.

## Safe to re-run

- The first time an operation changes, its original expressions are saved on the
  operation (attributes, group `SpindleLimit`). Every later run works from those
  originals, so moving a job from a 10k machine to a 20k one brings the speeds **back up**
  to what was programmed. Repeated runs never compound.
- If you edit an operation's speeds or feeds after a run, your edit is taken as the new
  original, and the preview says so.
- **Restore original speeds and feeds** puts every operation back and removes the saved
  values.
- The whole run is **one undo step**.
- Feeds written as formulas (e.g. lead-in = `tool_feedCutting * 0.8`) are left as formulas
  and follow the cutting feed. Literal values are rewritten in their own unit.
- After writing, every value is read back and checked against the expected ratio, with
  feed per tooth unchanged. If anything disagrees, that operation is put back and listed as
  failed.

## Tool libraries

Set **Run on** to *Tool libraries* to fit the libraries themselves instead of a document.
Tick one or more libraries in **Libraries**. The list covers the Local, Cloud, Network and
Hub locations; Fusion's own and sample libraries are read-only and are not listed. For
**Machine**, pick a machine from the Machine Library (its spindle max is used), or choose
*Enter value below* and type a max rpm.

Every milling tool's default cutting data and each of its presets get the same treatment as
an operation. The libraries are **changed in place**:

- The originals are saved on each preset (attributes, group `SpindleLimit`), so re-running
  for a different machine works from them and *Restore original speeds and feeds* puts the
  libraries back.
- The libraries are saved straight away. **Undo does not reverse this**; use Restore.
- After saving, each library is read back. If Fusion did not keep the saved originals, the
  change is reverted and listed as failed, so a later run can never compound.
- Documents that already use a tool keep their own copy until updated from the library.

## Skipped

Turning, additive and jet setups; suppressed operations; operations whose spindle speed is a
formula rather than a number; setups with no machine when the dialog's max rpm is 0.
Retract feed is not changed, because it is not a cutting feed.

## Install

1. Fusion -> **Utilities -> Add-Ins -> Scripts and Add-Ins** (Shift+S), **Add-Ins** tab.
   (If you added the old script version under *Scripts*, remove it there first.)
2. Click **+**, choose *Script or add-in from device*, and pick the `SpindleLimit` folder
   inside this repo.
3. Tick **Run on Startup** and click **Run**.
4. In the **Manufacture** workspace, click **Spindle Limit** (the tachometer icon) in the
   **Manage** panel, next to Tool Library.

Optionally, first select some setups, folders or operations in the browser and tick
*Selected only*. Hover over any dialog input for a full description.

You get a preview of every change and an **Apply?** prompt. Nothing changes until you say
yes. A CSV report of each run goes to `~/Documents/Spindle Limit reports/`.
**Regenerate** (changed toolpaths) is off by default; changed toolpaths must be regenerated
before posting either way.

## Files

| File | |
|---|---|
| `SpindleLimit/SpindleLimit.py` | Fusion side: dialog, reading and writing operations |
| `SpindleLimit/spindle_limit_core.py` | the arithmetic, with no Fusion imports |
| `SpindleLimit/resources/` | toolbar icons, generated by `tools/make_icon.py` |
| `HELP.md` | end-user help, for the App Store listing |
| `tools/package.py` | builds `dist/SpindleLimit-<version>.zip` for App Store submission |
| `SpindleLimit/test_spindle_limit_core.py` | `cd SpindleLimit && python3 -m unittest test_spindle_limit_core` - runs without Fusion |

The full-speed tag format is defined by `FULL_TAG_RE` in `spindle_limit_core.py`. Any tool
that writes tool libraries for use with this add-in must write the tag in that format.

## Publishing to the Autodesk App Store

1. Bump `version` in `SpindleLimit/SpindleLimit.manifest` (every resubmission needs a new one).
2. `python3 tools/package.py` -> `dist/SpindleLimit-<version>.zip` (tests and editor files
   left out).
3. Upload the zip in Publisher Corner on apps.autodesk.com, with `HELP.md` as the help
   document. Autodesk builds the Windows and Mac installers; test both before approving.
4. Before the first submission, measure startup time: set the environment variable
   `APPLOG_FOR_PERFORMANCE=yes`, start Fusion, and search its log for "ran script". The
   guideline is under 0.005 s.

## License

MIT. See [LICENSE](LICENSE).
