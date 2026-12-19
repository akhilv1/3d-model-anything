# Running the pipeline on neo-Mac-pro (or another GPU server)

This setup keeps the viewer and your captures on your laptop and moves two things to the
GPU server:

1. **The model loop**: an OpenAI-compatible endpoint (vLLM or llama.cpp server) that your
   coding agent uses while it follows the scan-to-threejs skill.
2. **The reconstruction worker**: `tools/worker/server.py`, which runs the skill's helpers
   (object segmentation, conversion, TSDF reconstruction, metrics) and any GPU jobs you
   define (COLMAP, Gaussian splatting, mesh extraction) on uploaded captures.

You can also use OpenAI's API for either model endpoint (see the end of this page).

## 1. Model server

Serve whichever model you want to drive the loop with an OpenAI-compatible API. With vLLM,
for example, pinning it to two GPUs and leaving the third for the worker:

```sh
CUDA_VISIBLE_DEVICES=0,1 vllm serve <model> --tensor-parallel-size 2 \
  --host 0.0.0.0 --port 8000 --api-key "$NEO_LLM_API_KEY" --served-model-name <name>
```

The skill's comparison step works with a text-only model (see step 5). If you also serve a
vision-language model, give it its own port (8001 in the example profile).

## 2. Worker

On the server, from a checkout of this repository (Python 3.11+; standard library for
the server itself; NumPy and Pillow for metrics; Open3D for `reconstruct_bundle`):

```sh
cp tools/worker/worker.example.json tools/worker/worker.json   # set "gpu", "python", extra tasks
export NEO_WORKER_TOKEN=$(openssl rand -hex 24)                 # keep this; clients need it
python3 tools/worker/server.py --host <tailscale-or-LAN-address> --port 8765 \
  --data /srv/3dma-worker --config tools/worker/worker.json
```

- Clients choose a task name and options; they never send commands. Built-in tasks are the
  skill helpers with checked options. Extra tasks run exactly the `argv` you list in
  `worker.json`, with `{input}`, `{output}`, `{options}` (a JSON file) and `{repo}` filled in.
- `"gpu"` sets `CUDA_VISIBLE_DEVICES` for jobs (per task with a task's own `"gpu"`), so
  reconstruction does not evict the model server's weights.
- Every request needs `Authorization: Bearer <token>`. Bind to the Tailscale or LAN address,
  not a public interface. Uploads are limited by `maxUploadGB` and extracted safely
  (regular files only, no paths outside the upload).

A systemd unit, for example:

```ini
[Service]
Environment=NEO_WORKER_TOKEN=<token>
ExecStart=/usr/bin/python3 /opt/3d-model-anything/tools/worker/server.py --host <address> --port 8765 --data /srv/3dma-worker --config /opt/3d-model-anything/tools/worker/worker.json
Restart=on-failure
```

## 3. Point the app at it

On your laptop:

```sh
cp compute.config.example.json compute.config.json
# replace NEO_MAC_PRO_HOST with the server's Tailscale name or address,
# and SERVED_MODEL_NAME with the --served-model-name you used
export NEO_LLM_API_KEY=...      # if vLLM was started with --api-key
export NEO_WORKER_TOKEN=...     # the worker's token
npm run compute -- use neo-mac-pro
npm run compute -- status       # ● ready / ✕ unreachable for each endpoint
```

`npm run dev` shows the same status in the viewer's **Compute** panel, where you can switch
profiles. Keys stay in your environment; the config file only names the variables.

## 4. Use it

Run helpers remotely:

```sh
S=.agents/skills/scan-to-threejs/scripts
python3 $S/worker_client.py run bundle_to_object --input data/captures-in/<session> --opt room=0 -o data/demos/<id>-object
python3 $S/worker_client.py run reconstruct_bundle --input data/captures-in/<session> \
  --extra data/demos/<id>-object/object.json --opt room_json=extra/object.json --opt voxel=0.004 -o data/scans/<id>-recon
```

Point an agent that speaks the OpenAI API (Codex CLI, OpenCode, Aider, …) at the model:

```sh
eval "$(npm run --silent compute -- env)"   # OPENAI_BASE_URL, OPENAI_MODEL, OPENAI_API_KEY from your key variable
npm run compute -- chat "Reply with the word ready"
```

Then ask the agent to use the scan-to-threejs skill as in the README.

## 5. Comparisons without a vision model

`CAP_METRICS=1` makes `cmp_photo.sh` render depth too and score each photo/render pair:

```sh
CAP_URL=http://localhost:5188 CAP_METRICS=1 CAP_CAPTURE_JSON=data/demos/<id>/object.json \
  .agents/skills/scan-to-threejs/scripts/cmp_photo.sh <id> 0 4 9
```

The JSON reports silhouette overlap and where it differs, width/height ratios, depth error
against LiDAR, edge agreement and color difference, with ranked plain-language issues a
text-only model can act on. Add `CAP_VISION=1` to also get a written review from the
profile's vision endpoint.

## OpenAI API

The `openai` profile sends the loop and the vision review to `https://api.openai.com/v1`
with the key in `OPENAI_API_KEY`; replace `OPENAI_MODEL_NAME` / `OPENAI_VISION_MODEL_NAME`
with the models you want. `neo-mac-pro+openai-vision` keeps the loop and the worker on
neo-Mac-pro and uses OpenAI only for the vision review. Photos and renders you check with
`--vision` are sent to that endpoint.
