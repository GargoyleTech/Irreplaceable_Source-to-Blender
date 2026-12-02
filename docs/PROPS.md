# Props & Prop Lightmaps (PPL)

## Static & Entity Props

Enable **Import prop models** to load static props (MDL v44–49) and supported dynamic/physics entity models from BSP pak and game mounts. Identical model parts share mesh datablocks (split as needed to stay within Eevee's draw-buffer limit), with per-instance transforms, skins, and object-linked materials.

Supported prop shaders: `VertexLitGeneric`, `UnlitGeneric`, `UnlitTwoTexture`, `Modulate` (including `$mod2x`), `Refract`, and `SolidEnergy`. Ordered VMT proxies (`TextureScroll`, `LinearRamp`, `Sine`, `Equals`, `TextureTransform`) compile to native Blender drivers starting at frame 1; engine-driven variables appear as keyframeable custom properties on the material.

## VHV Vertex Lighting

**Read prop lighting** loads embedded `sp_<index>.vhv` (LDR) or `sp_hdr_<index>.vhv` (HDR) vertex lighting from the BSP pak. Each lit instance stores:
- `SourcePropLightingRaw_*` (Byte Color, exact RGBA bytes)
- `SourcePropLighting_*` (Float Color, linear `(2 * encoded / 255)^2.2`, preserving overbright values > 1)

**Checksum validation**: MDL/VVD/VTX and VHV checksums plus all-LOD strip-group layouts must match before vertex colors are assigned. If a model was updated after map compile, matching group counts do not guarantee matching vertex order, so the importer records `CHECKSUM_MISMATCH` on `sbsp_prop_lighting_status` and leaves the prop Blender-lit instead of applying garbled colors.

## Prop Vertex Baking (Preview Only)

Select imported static props and click **Bake Selected Prop Vertices** in the **Source** sidebar, then **Preview Selected Prop Bake**. This bakes Cycles irradiance into a separate `SourcePropBakedLighting_*` attribute on each prop without altering imported VHV data. Vertex bakes are Blender preview-only and do not export to VHV/BSP.

## Per-Texel Prop Lightmaps (PPL)

Maps with compiled `texelslighting_<index>.ppl` files load them automatically when **Read prop lighting** is enabled. To rebake and export PPLs:

1. Select lightmapped static props and open **Source > Prop Lightmaps (PPL)**.
2. Click **Bake Selected Prop Lightmaps**. Shared **Bake Settings** control samples, bounces, device, adaptive sampling, denoising, and bounce materials.
   - **Reuse Matching LOD 0 Maps** (on by default) mirrors Source's LOD 0 texel reuse when lower LODs share identical dimensions/mips; disable to bake every LOD independently.
   - Wrapped UVs outside `0–1` are supported; animated base UV transforms are rejected.
3. Preview with **Preview Selected PPL Bake** (or switch back via the global lighting toggle).
4. Export with **Export PPLs to BSP Copy** (replaces embedded PPLs while preserving brush lightmaps and VHV files) or **Export Selected PPL Files** (writes loose `texelslighting_<index>.ppl`). Regular brush BSP exports also include completed PPL bakes from the same import.

Output keeps the original uncompressed format (e.g. TF2 `RGB888`) or converts block-compressed inputs to `BGRA8888`, writing linear-filtered mip chains encoded in Rec.709 (`0.5 * linear^(1/2.2)`).

> **TF2 LOD flicker tip**: If a lightmapped prop flickers between LODs in TF2, check its VMT (and any included parent VMT) for `$phong`. `VertexLitGeneric` only samples PPLs on its non-Phong/non-bumped path, so disable `$phong` in the VMT rather than relying on `mat_phong 0`.

## Limits

- Props without compiled PPL data cannot have new PPLs created or resized.
- Collision meshes, physics, lightwarp/Phong warp, half-Lambert, and tree sway are not reproduced.
- Cycles bakes approximate VRAD and do not reproduce in-game exposure or tone mapping.
