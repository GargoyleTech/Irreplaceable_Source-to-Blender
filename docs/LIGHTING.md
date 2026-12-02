# Lighting & Preview

## Blender-lit vs. Game Lightmaps

The **Blender-lit / Game lightmaps** switch at the top of the **Source** sidebar toggles all imported BSP surfaces in the scene (Material Preview or Rendered view):

- **Blender-lit**: Uses Blender/imported scene lights.
- **Game lightmaps**: Displays original imported lightmaps (with RNM or SSBump directional reconstruction when bump maps and directional passes are present) and prop VHV/PPL lighting.

Each material's `sbsp_use_game_lightmaps` custom property can also be toggled individually in **Material > Custom Properties**. By default, `$selfillum` and stored lightmap previews are camera-only; enable **Emissive materials cast light** on import to let them illuminate the scene.

## Imported Source Lights

**Import Source lights** (on by default) reads the active HDR or LDR `WORLDLIGHTS` lump (falling back to entities if absent) plus `env_projectedtexture` entities. Supported types: point, spot, sun, sky ambient, emissive surfaces, and projected lights.

Lights are placed under `Source BSP Lights - <map>` in two independent child collections:
- **Source Lights - Cycles**: Uses shared **Source SDK Light Controls** node groups reproducing VRAD's attenuation (`1 / (c + l*d + q*d^2)`), quintic distance fades, cutoff radius, and spotlight cosine/exponent fringes. Spotlights use native zero-blend Spot carriers (with drivers tracking **Outer Cone**) for Cycles Light Tree sampling. Aim along local `-Z`.
- **Source Lights - Eevee**: Uses native Blender lights calibrated on-axis at a representative distance, plus reflection sphere probes at compiled `env_cubemap` locations (default editable radius: 1024 HU).

The collection matching the active render engine is enabled on import; switch collections in the Outliner if you change render engines later. Sky ambient is added to an import-owned copy of the scene World.

## Adding Source Lights

Use `Add > Light > Source Point / Spot / Sun / Projected Light` in the 3D Viewport. These create Cycles Source shader lights matching the scale of any selected meter-converted map root (or set **Source Units per Blender Unit** in Adjust Last Operation). For a new projected light, assign an image to the **Projection texture** node inside its **Source Projected Light Controls** group.

## Shadows on Game Lightmaps (Cycles)

Enable **Set up shadows on lightmaps** at import (off by default, requires **Load original lightmap images**) to let newly added models cast shadows onto baked surfaces in Cycles final renders:

- Creates an auxiliary `Source BSP Shadows` view layer, linked shadow-catcher proxies for static map geometry, and compositor multiplication masked to surfaces displaying game lightmaps.
- Place added models in normal scene collections; they render normally and cast shadows using the scene's lights.
- Disable via **Shadows on lightmaps** in the **Source** sidebar or by switching to **Blender-lit** mode.

## Limits

- Emissive surface records approximate patch lights as cosine point emitters (patch shapes are not stored in the BSP).
- Stripped static light entities lose authored hard-fade distances and `SunSpreadAngle`.
- Eevee ignores light shader graphs (no projected textures, approximate attenuation/cones).
- Switchable/animated light styles, `light_dynamic`, sky visibility rules, and in-game tone mapping are not reproduced.
