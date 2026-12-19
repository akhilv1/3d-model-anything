---
name: scan-to-threejs
description: Rebuild editable Three.js rooms or single objects from 3D Model Anything iPhone/iPad exports, RoomPlan JSON, or GLB/glTF scans. Use for scan-based reconstruction and photo-guided refinement of modeled spaces and scanned objects, on local or remote compute (OpenAI-compatible model servers and a GPU worker).
---

# Scan to Three.js

Use captured geometry as measurement evidence and posed photos as visual evidence. Build editable geometry, then compare it against those inputs. Conversion produces a measured baseline; detailed reconstruction requires modeling and visual review.

A capture is a **room** (walls, openings, furniture) or an **object** (one thing on a tabletop, floor or turntable). For an object, read [object-capture.md](references/object-capture.md): segment it from its support with `scripts/bundle_to_object.py`, use LiDAR for scale and bounding box only, and recover shape detail from the photos. The rest of this skill applies to both unless it names walls or rooms.

## Inputs and coordinates

Read [house-capture.md](references/house-capture.md) for iPhone exports. The app's display name is 3D Model Anything; existing `house-capture/*` format identifiers and file layouts remain unchanged.

- For `house.json`, use `scripts/house_to_rooms.py` to select active scans and resolve placement. Separate sessions do not necessarily share a world frame.
- For a session or shared-room bundle containing `manifest.json`, use `scripts/bundle_to_room.py` for a room or `scripts/bundle_to_object.py` for an object. Preserve original capture indices; a single-capture export need not use index zero.
- For GLB/glTF, use `scripts/measure_scan.mjs`. Preserve original files and texture coordinates.
- Raw RoomPlan JSON supplies walls/openings and object bounds; it does not imply that photos or depth are present.

Use meters, +Y up and floor zero. Retain session-to-room and room-to-house transforms. Apply the same transformations to geometry, photo poses, lights and reference layers. Never infer session alignment from matching room names.

## Project setup

Read [project-layout.md](references/project-layout.md) for the companion viewer and commands. Its public office is an optional worked example, not the dimensions or quality requirement for another person's room. In an existing project, adapt to its conventions rather than copying over its application.

Keep new personal captures and generated comparisons ignored by Git. The public demo explicitly includes selected office model assets; that is not permission to publish other captures. Set `S` to this skill's actual `scripts` directory and run helper commands from the target project.

## Compute

Read [compute.md](references/compute.md) when the user names a compute server (such as neo-Mac-pro), an OpenAI-compatible model endpoint, or OpenAI. Heavy helpers (conversion, reconstruction, metrics, operator-defined COLMAP/splatting jobs) can run on the worker with `scripts/worker_client.py`; results come back as new local folders. Never put keys or tokens in files; profiles name the environment variables that hold them.

## Measure, model, compare

Establish the floor, wall planes, openings, ceiling steps and object dimensions before adding detail. Use orthographic scan renders and multiple photos to resolve ambiguous shapes. Record uncertainty rather than inventing measurements.

Read [modeling.md](references/modeling.md) for geometry, materials and wall cutaways; read [advanced-modeling.md](references/advanced-modeling.md) for detailed modeling and performance. Match the user's requested fidelity. For a detailed reconstruction, compare silhouettes, construction, material scale, surface graphics and lighting at the intended viewing distance. RoomPlan boxes are bounds, not finished furniture.

Prepare photos in the converted room's array order with `prepare_photos.py`. Preserve the camera pose and intrinsics; see the format reference for sensor orientation. Use the matched-camera tools:

```sh
CAP_URL=http://localhost:5188 "$S/cmp.sh" plan 'room=my-room&view=top&ppm=110'
CAP_URL=http://localhost:5188 "$S/cmp_photo.sh" my-room 0 13 26
```

These tools capture and stitch comparisons; they do not evaluate similarity. Inspect the results, identify concrete discrepancies, fix the largest, and repeat. If you cannot see images (a text-only model), set `CAP_METRICS=1` (and `CAP_CAPTURE_JSON` to the converted room/object JSON) so each pair is scored by `photo_metrics.py`, and work from its `largestIssues`; add `CAP_VISION=1` when the compute profile has a vision endpoint. Do not crop by non-black pixels: empty scan regions are evidence and cropping changes framing. Set `CAP_PYTHON` if Pillow is installed in another Python environment.

Preserve visual quality while optimizing: favor batching, instancing and idle rendering. Compare before/after full-quality images. Independently verify functionality and appearance; a build passing does not establish visual accuracy.

## Delivery

Implement `RoomModule` (objects: `kind: 'object'` and `buildObjectStage`) and register it in `demos/index.ts`. Use `referenceAvailable: false` when reference assets are intentionally absent. Preserve optional photo poses for comparison tooling. Check the production build, relevant viewer modes and browser errors. Include matched-camera evidence and explain which details are measured, modeled or approximate. House assembly uses validated placements, not a hard-coded example floor plan.
