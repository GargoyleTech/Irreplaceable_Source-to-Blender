# Brush Lightmap Baking & Export

## Workflow

1. Import the BSP with **Load original lightmap images** enabled (keep **Import Source lights** on to start from compiled map lighting, or add your own Blender lights).
2. Configure **Bake Settings** in the **Source** sidebar:
   - **Samples / Bounces / Device**: Cycles settings per pass. Enable **Adaptive Sampling** (active above 16 samples) and **Denoise** (turn off for raw measurements) as needed.
   - **Bounce materials**: **Surface materials** (default) uses a white diffuse receiver only on the first ray interaction and actual scene-lit surface shaders on later bounces (with stored lightmap/VHV/cubemap previews suppressed). **Uniform diffuse** uses constant reflectance.
   - **Batch size**: Controls temporary scratch memory vs. Cycles setup count without changing final lightmap resolution.
3. Run **Bake Map Brush Lightmaps** (bakes all visible, renderable static brush receivers in the active/latest import without changing selection) or **Bake Selected Base** / **Bake Selected Four Passes**.
   - Bump-lit faces receive `base` + `rnm0`/`rnm1`/`rnm2`; ordinary faces receive `base`.
   - Optional **2× lightmap resolution (experimental)** doubles luxel density on eligible brush faces up to Source's 35-sample-per-axis limit.
4. Inspect with **Preview Selected Bake**.
5. Run **Validate / Export BSP Copy** (select the original BSP as source):
   - Loose BSPs write to `lm/<original>.bsp`; VPK-mounted maps prompt for an output path. The source BSP/VPK is never modified.
   - **Experimental raw four-pass set** writes base + RNM blocks (preselected after 4-pass bakes). **Base only** keeps original RNM blocks intact.
   - Completed PPL prop bakes from the same import are automatically embedded in the same BSP copy.

## Storage & Color Management

- **Lightmap atlases** (**Use lightmap atlases**, on by default): Packs original and baked float lightmaps into 1024×1024 pages with replicated gutters and per-face texel-center clamping, keeping mesh `lightmap_atlas` UVs untouched. Disable on import to use individual per-face images.
- **Working space**: Bakes and packed float images stay in Blender's active linear working space (Rec.709, Rec.2020, or ACEScg) and convert back to Source's linear Rec.709 (without view transform or gamma) only on BSP export. Negative out-of-gamut channels clip to zero at export; HDR values > 1 are preserved. Unedited blocks keep their original BSP bytes verbatim.
- **Edge coverage**: Uncovered rectangle luxels are filled via 4-neighbor dilation from Cycles coverage alpha (preserving valid black samples). Narrow faces automatically bake at higher internal raster scales (up to 64×) and downsample back to original dimensions.

## Limits & Preserved Data

- Displacements, animated/multi-style lightmaps, shared lightmap groups, sky/unlit faces, and hidden receivers are not baked and retain their original BSP data.
- Export validates receiver geometry, transforms, UVs, and tangent metadata against the bake manifest; modified receivers must be rebaked.
- Directional RNM export is raw and experimental (no target-game exposure/upload calibration is applied).
- Exports requiring relocation of a compressed game-lump directory are rejected.
