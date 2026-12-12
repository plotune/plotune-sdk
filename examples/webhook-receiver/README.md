# Webhook receiver (TypeScript)

JSON posted to a local HTTP endpoint becomes live signals.  Every number and true/false in the body is a
sample; the URL path is the route, nested keys are joined with dots, and a top-level `time` (Unix seconds or
milliseconds) sets the sample time.

```bash
curl -X POST http://127.0.0.1:8787/ci -d '{"build": {"seconds": 84, "passed": true}}'
# signals ci/build.seconds and ci/build.passed
```

The settings choose the address, the port, an optional Bearer secret and the most signals it makes.  The
panel shows the requests, the routes as a pie and a warning for requests with a wrong secret.

```bash
(cd ../../typescript && npm ci)   # until plotune-sdk is on npm
npm install
node main.ts
```

Paste the printed address into Bridge Web or Desk, or let Desk start it from `plugin.json`.
