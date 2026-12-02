# Game Support & Differences

The importer reads BSP v20/21 maps, `gameinfo.txt` search paths (including custom folders and split VPKs), and embedded BSP pak files (which take precedence over game mounts). Point preferences or the map browser at the game installation, game folder (e.g. `tf`), `maps`, or `materials` folder.

## Profiles

| Game | Folder | Static Prop Versions | Notes |
| --- | --- | --- | --- |
| **Team Fortress 2** | `tf` | v4–v10 | Full support: VPK maps/assets, compressed lumps, VHV, PPL bake/export, common TF2 entities, detail foliage. |
| **Source Filmmaker** | `game/usermod` | v4–v10 | Supports BSP v21, `usermod` mounts, and ASCII (`keyvalues2`) `.dmx` session import. See VHV checksum note below. |
| **Garry's Mod** | `garrysmod` | v4–v10 | `LightmappedReflective` mirrors approximate Source render targets with live Blender reflections; `UnlitGeneric` brushes stay unlit in both modes. |
| **Portal 2** | `portal2` | v4–v10 | Automatically mounts the newest installed DLC's `gameinfo.txt` for proper search priority. Supports `SolidEnergy` fizzlers (animated additive approximation), `Refract` glass, and `env_projectedtexture` lights. |
| **Half-Life 2** | `hl2` | v4–v10 | Standard BSP/VPK/MDL support. DX8-only shaders (e.g. `$dudvmap`) are not reproduced. |
| **Black Mesa** | `bms` | v11 | Imports placement, skins, and 3-basis VHV directional lighting (using Black Mesa's rotated `gbprop` basis). Instance tint is saved as metadata only; alternate lighting mode and dynamic prop shadows are not reproduced. BSP lightmap export is unverified. |
| **CS:GO Legacy** | `csgo` | v10–v11 | Supports v11 uniform prop scale and 3-basis VHV directional lighting (CS:GO basis). Select the `csgo` folder explicitly if Steam discovery finds a different build. Map import and BSP export are unverified against live maps. |
| **Custom Source Game** | mod folder | v4–v10 | Point to any Source mod folder containing `gameinfo.txt`. |

## Cross-Game Notes

- **VHV checksum mismatches (common in SFM & older TF2 maps)**: Models updated after a map was compiled have different vertex layouts even if strip-group counts match. The importer verifies MDL/VHV checksums and falls back to Blender scene lighting on mismatch instead of applying scrambled vertex colors. Source's runtime lighting recomputation is not implemented.
- **3-basis VHV lighting (Black Mesa / CS:GO)**: All three linear BGRA samples are preserved and weighted by the normal map in Game lightmaps mode (or averaged when no normal map is present).
- **Working color spaces**: Linear Rec.709, Linear Rec.2020, and ACEScg are supported. VMT colors, lights, skies, and lightmaps convert into the file's working space on import and convert back to linear Rec.709 on BSP/PPL export.
- **SFM sessions**: Binary DMX must be converted to ASCII (`keyvalues2`) first. Single-target point, orient, parent, and aim constraints, facial flexes, attachments, cameras, lights, audio, and basic fullscreen overlays are supported. Particles, eye targeting, and complex constraints are not simulated.
