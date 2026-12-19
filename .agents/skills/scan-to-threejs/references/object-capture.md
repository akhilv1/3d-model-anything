# Object captures

A capture is either a **room** (walls, openings, furniture; walkable) or an **object** (one
thing on a support surface such as a tabletop, floor or turntable; orbited close up). Both
use the same app export (`house-capture/5` session bundles); nothing in the bundle format
changes. Decide which you have before converting: an object session usually has few or no
RoomPlan walls, photos that orbit one point, and a mesh dominated by a level surface.

## Capturing an object with the app

Use **Scan a room** and name the "room" after the object. Put the object on a plain,
non-reflective surface with some clear space around it (the support is found from the
surface visible around the object). Walk a full circle at two heights, then take close
shutter photos of details, labels, seams and the underside edges you can see. LiDAR on a
phone resolves roughly centimeter detail: treat it as scale and extent, not shape detail.

## Convert

```sh
python3 "$S/bundle_to_object.py" data/captures-in/<session> --room <N> \
  -o data/demos/<id>/object.json --plan data/demos/<id>/plan.png
python3 "$S/prepare_photos.py" data/captures-in/<session> data/demos/<id>/object.json data/web-assets/<id>/photos
```

`bundle_to_object.py` (standard library; `--plan` needs Pillow):

- finds the object where the photo directions converge (`--center x,y,z` in session
  coordinates overrides this; read a point off the plan or the mesh),
- finds the support as the busiest level plane in a ring around the object,
- keeps the connected LiDAR cluster above that plane nearest the object (plus detached
  parts over the same footprint, such as a lid),
- fits an oriented footprint box (longest side along X) and height,
- writes `object.json` in the **object frame**: meters, +Y up, support at y = 0, footprint
  centered on the origin; `object-points.ply` with the segmented points in that frame; and
  the photos converted with the same fields as `bundle_to_room.py`, plus `distance` and
  `objectInFrame` to pick useful views.

Check the plan first. Orange is the segmented object, gray its surroundings, the blue box
the fitted bounds. If part of the object is gray (cut off) raise `--radius`, lower
`--clearance` for flat objects, or pass `--center`. Warnings in `object.json` say when the
photos do not converge, the object fills the search radius, or it is very thin.

## Model

Use LiDAR for **scale and bounding box only**: overall width/depth/height, where it
touches the support, and gross proportions. Recover the silhouette, profiles, fillets,
holes, text, graphics and materials from the photos: pick 3–6 photos with
`objectInFrame` true at different angles, including the closest ones, and measure
features as fractions of the known bounding box. Do not fit geometry to LiDAR noise.

Build the module with `buildObjectStage` from `packages/room-runtime/object-stage.ts`. It
adds studio lighting scaled to the object, a contact-shadow surface, close-up cameras, and
Scan/Overlay from `object-points.ply` (or a reconstructed `.ply`/`.glb`):

```ts
import scan from '../../data/demos/<id>/object.json';
const photos = scan.photos.map((p, i) => ({ ...p, url: `/<id>/photos/${String(i).padStart(4, '0')}.jpg` }));
export const myObject: RoomModule = { id: '<id>', label: '<name>', kind: 'object', async build() {
  const model = new THREE.Group(); /* … */
  return buildObjectStage({ model, size: scan.bounds.size as V3, photos, referenceUrl: '/<id>/object-points.ply' });
} };
```

Register it in `demos/index.ts` with `kind: 'object'`. `demos/sample-object/` is a small
procedural example. Copy `object-points.ply` into `data/web-assets/<id>/` for Scan/Overlay.

## Compare

The capture page treats objects specially: orthographic views (`view=top|n|s|e|w|up`) frame
the object's box from outside with a default 2500 px/m; `src=depth` renders camera-space
depth for metrics; the support surface is hidden in depth renders (`stage=0|1` forces it).

```sh
CAP_URL=http://localhost:5188 CAP_METRICS=1 CAP_CAPTURE_JSON=data/demos/<id>/object.json \
  "$S/cmp_photo.sh" <id> 0 4 9
```

Read `ph-<id>-N-metrics.json`: `largestIssues` lists concrete problems (too wide/narrow,
missing or extra geometry by image region, depth offset, color). See compute.md.

Optional dense reconstruction for a visual reference (neo-Mac-pro worker or local Open3D):
`reconstruct_bundle.py <bundle> --room object.json --voxel 0.004 --max-depth 1.2` works
because the object frame is a valid `worldToRoom` transform.
