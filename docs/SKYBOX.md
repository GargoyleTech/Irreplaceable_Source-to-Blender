# Skyboxes

## 2D Skybox

**Import 2D skybox** (on by default) loads the six sky VMT/VTF faces specified by `worldspawn` (preferring HDR formats in HDR mode, including RGB-scale and 3-exposure skies) and packs them into the `.blend` file. The sky appears on 2D sky faces, 3D skybox boundaries, and in an import-owned copy of the scene World for camera, reflection, and refraction rays without altering existing World diffuse lighting. Missing faces render magenta and are logged to the System Console.

## 3D Skybox (Cycles)

**Set up 3D skybox (Cycles)** (on by default) detects `sky_camera` entities and assigns a one-sided **Ray Portal BSDF** material to world `SURF_SKY` faces, mapping rays into the miniature skybox at `sky_camera_origin + ray_origin / sky_camera_scale`.

- Requires **Cycles** (Rendered view or final render). Eevee and Material Preview do not support Ray Portal BSDF.
- Increase camera and viewport **Clip End** if distant sky faces clip out.
- **Moving stacked skyboxes**: If a 3D skybox sits above the playable area and casts sun shadows onto the map, click **Select 3D Skybox Camera** in the **Source** sidebar and move the empty sideways. Grouped skybox geometry/props/lights move with it and the portal updates automatically.

## Limits

- Sky fog, PVS/area masking, and runtime `sky_camera` changes are not reconstructed.
- Maps with multiple `sky_camera` entities use the first camera and log a warning.
- If a skybox shares a BSP area with a player spawn or lacks area data, objects are left ungrouped and must be parented to the skybox control manually before moving.
- Lighting seen through a Ray Portal can be noisy because Cycles cannot importance-sample lights through portals.
