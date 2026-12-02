# Irreplaceable - A Blender addon for working with Source Engine assets.

## SELF-UPDATE INSTALL: add `https://freeminecraft.zip/blender-extensions/index.json` as a remote extension repository

Blender 5+ add-on for importing Source Engine maps (`.bsp` format) and ASCII Source Filmmaker (`.dmx`) sessions, with Cycles lightmap baking and non-destructive BSP-copy export.

## Features

- **Map import and direct asset mounting**: Brush faces, displacements, overlays, decals, foliage, and some common entity types. Reads both loose assets and ones packed within VPK/BSP files.
- **Props**: Static and dynamic/physics MDL v44–49 props with skins, VHV vertex lighting, and `.ppl` lightmaps.
- **Materials & shaders**: Lossless VTF loading repacked to DDS to avoid de/recompression with Blender shader graphs for common shader types.
- **Lighting & skyboxes**: Source Engine lights (point, spot, sun, sky ambient, emissive surfaces, `env_projectedtexture`) approximated with Cycles light nodes, 2D HDR/LDR skies, Cycles 3D Ray Portal skyboxes, and a scene-wide **Blender-lit / Game lightmaps** switch.
- **Cycles baking & BSP export**: Material-aware brush lightmap baking (base or 4-pass RNM, optional 2× resolution), static-prop vertex lighting preview bakes, per-texel prop lightmap (`.ppl`) baking, and safe export to a separate BSP copy or loose `.ppl` files.
- **SFM sessions**: Imports ASCII (`keyvalues2`) `.dmx` shots, cameras, rigs, facial flexes, attachments, lights, constraints, sound/overlay tracks, and the session's referenced map.


## Setup/use

- Cycles is required for 3D skyboxes, Source light shaders, lightmap shadows, and baking
- Under **Source Game Paths** in the addon settings, choose your default game and optionally set paths to game or mod folders (leave blank to auto-discover Steam libraries).

- **Browse mounted maps**: `File > Import > Source Game: Browse Mounted Maps`
- **Import a loose BSP**: `File > Import > TF2 BSP Faces + Lightmaps + Displacements (.bsp)`
  - Enable **Convert Hammer units to meters** to parent the map to a scaled empty (`1 HU = 0.0254 m`).
  - Disable **Load original lightmap images** for faster Blender-lit-only imports.
- **Toggle light mode**: Use **Blender-lit / Game lightmaps** at the top of the 3D Viewport **Source** sidebar (`N`). (Sorry, I hate N panel bloat too)
- **Create new Source-style lights**: `Add > Light > Source Point / Spot / Sun / Projected Light`.
- **Light bake/export**: Use **Brush Lightmaps** or **Prop Lightmaps (PPL)** in the **Source** sidebar, then **Validate / Export BSP Copy** (writes to `lm/<map>.bsp` for loose BSPs or prompts for a save path for VPK maps).
- **Import SFM session**: `File > Import > Source Filmmaker Session ASCII (.dmx)`. Convert binary DMX files to `ascii` with dmxconvert.exe first.



## Further documentation

Profiles are built in for TF2, SFM, GMod, Portal 2, HL2, Black Mesa, and CS:GO.

- [Game Support & Differences](docs/GAMES.md)
- [Lighting & Preview](docs/LIGHTING.md)
- [Skyboxes](docs/SKYBOX.md)
- [Props & Prop Lightmaps (PPL)](docs/PROPS.md)
- [Brush Lightmap Baking & Export](docs/BAKING.md)
- [Additional dev context to point coding models at](docs/ARCHITECTURE.md)

## Disclosures

This is a brand new release. It will be buggy and incomplete. Presently, it is a toy rather than something to actively incorporate into your workflow.

Slopcode meter: Moderate. While all implementation has been overseen by a human, there are presently still significant portions of the codebase that have not been audited and UI elements that are inconvenient and disorganized.
License: [The Unlicense](LICENSE)