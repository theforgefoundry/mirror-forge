# Mirror Forge

**Interactive multi-axis mirroring with live preview and clean normals — for Blender 4.0+.**

Free. GPL-3.0. Part of the [Game Asset Pipeline Toolkit](https://theforgefoundry.in) by [The Forge Foundry](https://github.com/theforgefoundry).

---

## What it does

Mirroring an object into a real, separate duplicate in Blender means scaling by −1 — which leaves you with negative scale, inside-out normals, and transforms that confuse rigs and exporters. Mirror Forge does the mirror interactively and bakes the result clean:

- Live orange preview with an animated mirror plane
- Automatic normal correction and positive scale on the result
- Auto-renaming of `_L`/`_R`, `.L`/`.R`, `-L`/`-R`, `L_`/`R_`, `_left`/`_right` conventions
- Four pivot modes: World Origin, 3D Cursor, Active Object, Individual Origins
- Global or local axes (`TAB`)
- Linked instance vs. real copy toggle (`I`)
- In-tool undo (`Ctrl+Z`) — step back through axis / pivot / space changes without cancelling
- Works on any object type (meshes, empties, curves, lights)

## Install

**Blender 4.2+ (recommended):** Install as an extension from [extensions.blender.org](https://extensions.blender.org) — search for *Mirror Forge*.

**Any Blender 4.0+:** Download [`mirror_forge.py`](mirror_forge.py), then in Blender go to **Edit → Preferences → Add-ons → Install…**, pick the file, enable *Mirror Forge*.

**From this repo:** Clone and either symlink `mirror_forge.py` into your Blender addons folder, or install the file as above.

## Use

1. Select the objects you want to mirror (Object Mode).
2. Press **`Ctrl+Shift+M`**.
3. Tap an axis key: **`X`**, **`Y`**, or **`Z`**.
4. Adjust as needed:
   - `Shift+X/Y/Z` — mirror across the *other two* axes
   - `TAB` — toggle Global / Local space
   - `P` — cycle pivot (World / Cursor / Active / Individual)
   - `I` — linked instance vs. real copy
   - `Ctrl+Z` — undo last change inside the tool
5. **Click** or press **`Enter`** to confirm.

Or use the N-panel presets (Mirror X World / Cursor / Active…) for muscle-memory operations.

## Support

- **Issues & bug reports:** [GitHub Issues](https://github.com/theforgefoundry/mirror-forge/issues)
- **Docs & video walkthrough:** [theforgefoundry.in](https://theforgefoundry.in)

## Part of the Pro Bundle

Mirror Forge is one of two free tools that ship alongside the paid **Game Asset Pipeline Toolkit** — a full Blender-to-engine workflow covering UV management, LOD generation, collision shapes with Unreal naming conventions, and pre-export validation.

**Pro Bundle: $59 one-time** — [see the full toolkit at theforgefoundry.in](https://theforgefoundry.in).

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).

Blender addons must be GPL — this is a Blender requirement, not just ours.
