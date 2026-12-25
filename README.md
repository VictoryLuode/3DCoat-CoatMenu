[![License: GPL-3.0](https://img.shields.io/static/v1?label=License&message=GPL-3.0&color=blue)](LICENSE)
[![3D-Coat](https://img.shields.io/static/v1?label=3D-Coat&message=2025&color=3aa5dc)](https://3dcoat.com)
[![YouTube](https://img.shields.io/static/v1?label=YouTube&message=@VictoryLuode&color=red&logo=youtube&logoColor=white)](https://www.youtube.com/@VictoryLuode)
[![ArtStation](https://img.shields.io/static/v1?label=ArtStation&message=victoryluode&color=0077b5&logo=artstation&logoColor=white)](https://www.artstation.com/victoryluode)
[![X](https://img.shields.io/static/v1?label=X&message=@victoryluode&color=black&logo=x&logoColor=white)](https://x.com/victoryluode)
[![Website](https://img.shields.io/static/v1?label=Website&message=victoryluode.com&color=ff5200)](https://www.victoryluode.com)

<h1><img src="docs/coatmenu-logo.png" width="60" alt=""> CoatMenu</h1>

> Custom pop-up action menus for **3D-Coat** — at the cursor, from a hotkey.

![CoatMenu: a menu popped up at the cursor, and one opened as a radial pie](docs/coatmenu-poster.jpg)

CoatMenu puts a custom list or pie menu at the pointer. It grew out of
[Krita MenuBelt](https://github.com/VictoryLuode/Krita-Menubelt). Each menu can
have its own 3D-Coat shortcut. You can also open a different menu in each room
with the same shortcut.

**Source and releases.** This guide describes the current source tree.
Versions in the [changelog](CHANGELOG.md) newer than the latest
[release](https://github.com/VictoryLuode/3DCoat-CoatMenu/releases) are
available from source only. The images below show the earlier interface.

## Quick start

1. Open **Scripts ▸ CoatMenu ▸ Edit menus**. Choose a menu, then choose **List**
   or **Pie**. The initial set is **QuickTool**, **Add** and **Shade**.
2. Find a command on the right. Double-click it or use **Add to …**. The target
   and remaining capacity are shown above the button. Select a group to add to
   that group.
3. Click **Preview**. Clicking an item highlights it in the editor without running
   anything. Browse nested groups, or drag a pie slot to pin a direction. Drag
   to the centre to return to **Auto**.
4. Choose **Save & apply**. Newly registered entries may need a 3D-Coat restart
   or **Stop** and **Start** under **Windows ▸ Panels ▸ Extensions** to appear.
5. Hover the menu entry in **Scripts ▸ CoatMenu**, press `End`, then press your
   shortcut. 3D-Coat owns the binding. CoatMenu reads `Options_Hotkeys.xml`
   and never writes to it.

![A CoatMenu list and a CoatMenu pie](docs/demo-list-pie.jpg)

By default the menu stays open when you release the shortcut. Click an action,
or use `↑` and `↓` to select one and `Enter` to activate it. `→` opens a group.
`Esc` or `←` returns to the parent. At the root, `Esc` closes the menu. A click
outside also closes it. Digits `1` through `9` select an actionable list row
or the indicated button of a pie slot. A digit used to open a menu needs a new
press to select an item.

**Options ▸ Select on hotkey release** is optional. Hold the shortcut, move
the pointer onto an action, then release to run it. Releasing without moving
far enough or over empty space cancels. The editor's previews never run
commands, scripts or sequences.

## Install on Windows

The extension runs inside 3D-Coat with Python and PySide6. The development
checks use 3D-Coat 2025's bundled Python 3.11 and native definitions, a
simulated host and offscreen Qt. The standalone installer supports Python 3.8+
and uses the standard library.

**2026 compatibility.** Tests cover separate profile layouts, Python discovery
under ProgramData, both package formats and startup against a simulated API.
A real 3D-Coat 2026 session still needs verification. When reporting a problem,
include the exact build, installation method, the first action you tried and a
redacted diagnostic report.

### Native package

1. Download `CoatMenu-<version>.3dcpack`. Choose **Addons ▸ Install Extension**
   (or **File ▸ Install extension** in older builds) and select the file.
2. Under **Windows ▸ Panels ▸ Extensions**, select CoatMenu, press **Start**
   and enable **Auto-Launch** if desired.
3. Restart 3D-Coat once to load the Scripts entries.

The package adds the extension files. The first startup creates the launchers
and menu XML. Use the ZIP installer for managed upgrades, backup restoration
and removal.

### ZIP or source checkout

Extract `CoatMenu-v<version>.zip`, or use the repository root. Close 3D-Coat
after saving your work. Run `install\install.cmd` and restart 3D-Coat. The
installer checks that the selected interpreter runs before using it. You can
also run `python install/install.py` from the project folder.

Launch the intended 3D-Coat build once to create its profile. A **profile** is
the folder containing `UserPrefs`. If multiple profiles are found, automatic
installation stops. Pass the exact profile, including a custom location
selected with `doc_folder.txt`. For a profile named `3DCoat2026`, use PowerShell
from the extracted folder.

```powershell
.\install\install.cmd --documents "$HOME\Documents\3DCoat2026"
```

Use the same `--documents` argument when updating or uninstalling. The
installed extension resolves its own profile before using the host's path
hints. Each profile has independent menus, settings, logs and backups.

## Edit and reuse menus

![The CoatMenu editor](docs/demo-editor.jpg)

| Task | How |
|---|---|
| Find an item | Search by label, command ID, room or source. Filter by room, category and source. **Refresh** reloads host definitions and personal sources. The star toggles favorites. **Recent** lists up to 30 recently run commands and scripts. |
| Arrange a menu | Drag rows, double-click a label or right-click to duplicate, copy, move, promote a group or locate a missing script. **Expand** controls how a group opens. **Position** pins an independent pie slot. |
| Check the layout | Preview follows the selected tree row. With the Preview button focused, use arrows, digits, `Enter` and `Esc` to navigate. The editor highlights repeated commands, competing directions and missing scripts. Crowded pies use submenus or a scrollable list without changing the saved layout. |
| Work in batches | Select several items or use **Add all**. Review duplicates, available rows and extra menus before confirming. Limits are 40 menus and 200 rows per level. Split large batches into additional menus when slots are available. Undo restores the entire batch in one step. |
| Reuse a shortcut | In **Rooms**, preview and assign a destination menu for each room. Routing follows one assignment. The source menu is used when the destination is missing. The menu picker explains current, global, other-room and old bindings. Renaming can change a launcher ID and require rebinding in 3D-Coat. |
| Recover a starter | Use **+ New ▸ Built-in lists** to restore a deliberately deleted menu. **+ New ▸ Compare built-in menus** shows the current build's rows alongside yours and can add an independent copy. |
| Transfer menus | Export the current menu or all menus. On import, check just the menus you want. Existing matches start unchecked. Choose copy or replacement and inspect the comparison or the JSON changes. Whole-draft replacement is explicit. Check script paths and trust the script before running it. |
| Change language | **Options ▸ Language** follows the host, English or 简体中文. Personal menu labels and command IDs stay as authored. |

Edits, imports, room assignments and layout changes are drafts. `Ctrl+Z` undoes
and `Ctrl+Y` redoes. Use **Save & apply** or `Ctrl+S` to update the active menus.
Favorites, recent items, language and release behavior are stored separately
in `data/preferences.json`.

## Data and recovery

The extension folder is `<profile>/UserPrefs/Scripts/cExtensions/CoatMenu/`.
Menus are in `data/menus.json`. Export before a major change.

- **First start.** Starter commands are checked against native `cTemplates`
  menu and tool definitions and IDs from `data/Languages/English.xml`.
  Personal shortcuts and custom tools supplement search. An unmatched tool
  filename remains visible but cannot run as a guessed ID. A command's actual
  availability still depends on the build, active tool, room and scene.
  If the installer lacks native definitions, the extension retries at startup.
- **Updating.** The installer can append whole missing starters while preserving
  existing menu entries, renamed presets, deliberate deletions and intentionally
  empty configurations. Existing menus are never filled in from refreshed
  defaults. Insufficient capacity leaves the original document intact.
- **History.** A changed save keeps up to ten previous versions beside the
  original. Use **Options ▸ Restore saved version**, review, apply to the draft
  and save. If an external edit blocks saving, export your draft first or use
  **Options ▸ Reload from disk**. Undo brings back the previous draft.
- **Incomplete data.** Oversized or unsupported entries open read-only. Export
  the entire original file before splitting the affected menu. A malformed
  `menus.json` is moved to `menus.json.unreadable-<timestamp>`. Restore a valid
  copy to `data/menus.json` before restarting or reinstalling. A quarantine
  blocks automatic recovery while the active file is missing.
- **Registration.** If the JSON was saved but Scripts registration is incomplete,
  use **Options ▸ Retry registration**. It uses the saved file and leaves the
  current draft alone. Diagnostics distinguish existing, newly inserted,
  unconfirmed and failed registrations.
- **Diagnostics.** **Options ▸ Diagnostics** displays a passive report and can
  copy a redacted version. The separate tool test switches tools only after
  confirmation and checks restoration. The Scripts diagnostic entry writes
  `data/doctor.txt`. Check `CoatMenu.log` and `python_error.txt` in the profile.
  Review any report before sharing it.

### Uninstall and restore

Close 3D-Coat and run `install\install.cmd --uninstall`. Use `--documents`
for a specific profile. The installer verifies the backup before removing
managed files. It preserves personal folders, settings, history and quarantines.

The backup is `<profile>/CoatMenu-menus-backup.json`, alongside `UserPrefs`.
A legacy `lists.json` alone uses the same backup name. If both files exist,
the additional backup is `<profile>/CoatMenu-lists-backup.json`. A later ZIP
install can restore the primary backup if there is no active or legacy file
and recovery is clear. Keep a separate copy when moving between machines.

## Development checks

Each test script runs in its own process. Installation tests use temporary
profiles. Run the full suite in Bash from the project root.

```bash
bash verify.sh
python tools/make_release.py --out dist/local-review
```

The builder verifies the exact files and bytes in both archives against the
installer's allowlist. Use the output directory above to keep local builds
separate from published artifacts. A real host acceptance pass should include
cold startup, opening the editor first, binding and reopening after a restart,
running all three menus, switching rooms and opening at monitor edges.

## License

GPL-3.0. See [LICENSE](LICENSE).
