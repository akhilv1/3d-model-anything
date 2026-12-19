// Dev-server endpoints for the viewer's Compute panel. Health checks run here, server side,
// so the browser needs no CORS access to the model servers and never sees API keys.
//   GET  /__compute/status          active profile (no secrets) + live endpoint checks
//   POST /__compute/profile {name}  switch the active profile (writes compute.config.json)
import { checkCompute, publicView, resolveCompute, setActiveProfile } from './config.mjs';

const json = (res, status, body) => {
  res.statusCode = status;
  res.setHeader('Content-Type', 'application/json');
  res.setHeader('Cache-Control', 'no-store');
  res.end(JSON.stringify(body));
};

// Only the viewer itself may change settings: reject cross-site requests to the local server.
const sameOrigin = (req) => {
  const origin = req.headers.origin;
  if (!origin) return true;
  try { return new URL(origin).host === req.headers.host; } catch { return false; }
};

export function computeEndpoints() {
  return {
    name: 'compute-endpoints',
    configureServer(server) {
      server.middlewares.use('/__compute', async (req, res) => {
        try {
          if (!sameOrigin(req)) return json(res, 403, { error: 'cross-origin request refused' });
          if (req.method === 'GET' && (req.url === '/status' || req.url?.startsWith('/status?'))) {
            const resolved = resolveCompute();
            return json(res, 200, { ...publicView(resolved), health: await checkCompute(resolved) });
          }
          if (req.method === 'POST' && req.url === '/profile') {
            let body = '';
            for await (const chunk of req) { body += chunk; if (body.length > 4096) throw new Error('body too large'); }
            const { name } = JSON.parse(body || '{}');
            setActiveProfile(String(name));
            return json(res, 200, { ok: true, active: String(name) });
          }
          json(res, 404, { error: 'not found' });
        } catch (error) {
          json(res, 400, { error: String(error.message ?? error) });
        }
      });
    },
  };
}
