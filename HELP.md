# Spindle Limit - Help

Spindle Limit fits the speeds and feeds in Autodesk Fusion to the machine you will run on.
It lowers the spindle speed to your machine's maximum and slows every feedrate by the same
ratio, so each tool still cuts at its programmed chip load (feed per tooth).

## Why you need it

Fusion stores spindle speed and feedrate as two separate numbers. If a tool asks for more
rpm than your spindle has, many controls and posts cap the rpm but keep the full
feedrate. The chip load then goes up by the same ratio, which can break small tools at
once. Spindle Limit lowers both together.

## Where to find it

After installing, open the **Manufacture** workspace. **Spindle Limit** (tachometer icon)
is in the **Manage** panel, next to Tool Library.

## What it changes

For every milling operation (or tool preset):

| | |
|---|---|
| Spindle speed | lowered to the machine's maximum, if it is above it |
| Cutting, lead-in, lead-out, plunge, ramp and transition feeds | scaled by the same ratio |
| Surface speed | scaled by the same ratio |
| Feed per tooth and feed per revolution | **unchanged** |
| Retract feed | unchanged (it does not cut) |

Feeds written as formulas (for example `tool_feedCutting * 0.8`) stay as formulas and
follow the cutting feed.

**You see every change before it is made.** A preview lists each operation's old and new
values, and nothing changes until you answer **Apply?** with yes.

**Regenerate your toolpaths** before posting. The add-in can do it for you (the
*Regenerate* option, off by default).

## Using it on a CAM document

1. Open the document and click **Spindle Limit**.
2. **Run on:** *Open CAM document*.
3. **Max rpm from:** *Each setup's machine* uses the spindle maximum of each setup's
   machine (Machine Library). Setups without a machine use the number you type in the
   dialog. Choose *The value below, for every setup* to use your number everywhere.
4. Optionally, select setups, folders or operations in the browser first and tick
   *Selected only*.
5. Check the preview and confirm.

## Using it on tool libraries

1. **Run on:** *Tool libraries*.
2. Tick the libraries to change. Local, Cloud, Network and Hub libraries are listed;
   Fusion's own and sample libraries are read-only and do not appear.
3. **Machine:** pick a machine from your Machine Library, or *Enter value below* and type
   a max rpm.
4. Check the preview and confirm.

Libraries are **changed and saved in place**. Documents that already use a tool keep
their own copy until you update them from the library.

## Undoing changes

- **In a document**, the whole run is one undo step (Ctrl+Z / Cmd+Z).
- **Restore original speeds and feeds** puts everything back, in documents and in
  libraries. It is the only way to undo a library change - Fusion's Undo does not reverse
  library edits.
- The original values are saved the first time anything changes. Every later run starts
  from those originals, so running again for a faster machine brings the speeds back up,
  and repeated runs never stack.
- If you edit speeds or feeds by hand after a run, your edit becomes the new original. The
  preview tells you when this happens.

## Raising tools to full speed (optional)

Some tool libraries are built with speeds capped below the tool maker's recommendation.
They can record the full speed at the end of each preset's description as a tag like
`[FULL rpm=16806.8124 sfm=550]` (a prefix such as `[ACME-FULL ...]` is also accepted).
With **Raise tagged tools** ticked, operations using a tagged preset go up toward that
full speed, never above it or above the machine's maximum, and their feeds are raised by
the same ratio. Presets without a tag are only ever lowered.

## What is skipped

- Turning, additive and waterjet/laser/plasma setups
- Suppressed operations
- Operations whose spindle speed is a formula rather than a number
- Setups with no machine when the dialog's max rpm is 0

## Safety checks

After writing, every value is read back and compared with the expected result. If
anything disagrees, that operation (or library) is put back as it was and listed as failed
in the summary.

## Reports

Each run writes a CSV listing every change to `Documents/Spindle Limit reports/` in your
home folder.

## Uninstalling

**Utilities > Add-Ins > Scripts and Add-Ins**, **Add-Ins** tab: select Spindle Limit and
click **Stop** and untick **Run on Startup**, then uninstall it the way the Autodesk App
Store installer describes for your platform. Values already changed stay changed; run **Restore original speeds and feeds**
first if you want them back.

## Support

<!-- TODO: support email or URL before submitting -->
