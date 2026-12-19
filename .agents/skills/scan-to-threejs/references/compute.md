# Compute endpoints

Where the work runs is a **compute profile** in the repository's `compute.config.json`
(copy `compute.config.example.json`; ignored by Git). A profile has up to three endpoints:

- `llm`: an OpenAI-compatible chat endpoint for the coding/modeling loop (vLLM, llama.cpp
  server, OpenAI, …). The repository does not call it itself; agents that support the
  OpenAI API are pointed at it with `npm run compute -- env`.
- `vision`: optional OpenAI-compatible vision model for a written render-vs-photo review.
- `worker`: `tools/worker/server.py` on a GPU server for conversion, reconstruction and
  operator-defined jobs (COLMAP, splatting, mesh extraction).

`local` is the original workflow: everything on this computer. `neo-mac-pro` uses the GPU
server; `openai` uses OpenAI's API; profiles can mix (e.g. local model loop with OpenAI
vision). Choose with `npm run compute -- use <profile>`, `MA_COMPUTE_PROFILE`, or the
viewer's Compute panel. `MA_LLM_BASE_URL`, `MA_LLM_MODEL`, `MA_VISION_*`, `MA_WORKER_URL`
override single fields. Keys and tokens are only read from environment variables the
profile names (`apiKeyEnv`, `tokenEnv`) or `MA_LLM_API_KEY`/`MA_VISION_API_KEY`/`MA_WORKER_TOKEN`.

```sh
npm run compute -- status            # which endpoints are reachable
python3 "$S/compute_config.py"       # same resolution, from Python
python3 "$S/worker_client.py" health
python3 "$S/worker_client.py" run bundle_to_object --input data/captures-in/<session> --opt room=0 -o data/demos/<id>-object
```

Worker tasks: `bundle_to_object`, `bundle_to_room`, `bundle_plan`, `prepare_photos`
(`--extra converted.json --opt converted=extra/<name>`), `reconstruct_bundle`
(`--opt room_json=extra/<name>`), `photo_metrics`, plus tasks the server's `worker.json`
defines. Inputs upload once per content hash; output folders must be new.

## Checking renders without a vision model

A text-only model cannot look at comparison images. Use numbers instead:

```sh
python3 "$S/photo_metrics.py" --photo <upright photo> --render <model render> --depth <depth render> \
  --capture <object.json|room.json> --photo-index N -o metrics.json --heatmap metrics.png [--vision]
```

or `CAP_METRICS=1` with `cmp_photo.sh`. Reported:

- `silhouette`: IoU against the LiDAR points projected into the photo, missing/extra
  fractions, width/height ratio, centroid offset, and a 3×3 grid of where they differ.
  LiDAR silhouettes are coarse (about a centimeter); act on large, consistent differences.
- `depth`: model surface vs LiDAR distance (median, 90th percentile, signed median; positive
  means the model surface is behind the scan).
- `edges`: photo vs render edge F-score (detail, seams, graphics, proportions).
- `color`: ΔE after one exposure gain, and mean L*a*b* of each.
- `ssim`, `summary` (sentences) and `largestIssues` (ranked, concrete).

Fix the largest issue, re-render the same cameras, and compare the numbers. Rising IoU and
edge F-score with falling depth error means progress. The metrics do not replace looking at
the images when a vision model or a person is available; with `--vision`, the profile's vision
endpoint returns a written list of differences (it receives the photo and render).
