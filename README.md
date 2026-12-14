# NetRouteAI

Draw a network, deploy it as a real Docker/FRR lab, then measure how different routing methods actually forward packets.

The designer canvas is the source of truth. Addresses you see there are allocated by the backend and used by the routers, so the network you draw is the network you measure.

## What it does

- Draw routers, switches, PCs and links on a canvas.
- Plan addresses and OSPF costs without starting Docker.
- Deploy the drawn topology as a live lab.
- Measure latency, loss, throughput and OSPF convergence from inside the containers.
- Compare OSPF, Random Forest and DQN routing.
- Steer traffic along a chosen path and watch the packet animation follow the measured route.

## Quick start

```bash
./start.sh              # API on :8000, UI on :3000
./start.sh --lab        # also create the lab if no containers are running
./start.sh --status
./start.sh --stop
```

Open <http://localhost:3000>.

The first deploy takes about 40 seconds while OSPF forms adjacencies and learns routes. The Deploy button says so.

## Deploy with Docker Compose

```bash
docker compose up -d --build
BIND_HOST=0.0.0.0 docker compose up -d --build   # reachable on the LAN
```

Open <http://localhost> (or `:80` on the bound host). nginx serves the built UI and proxies the API, so the browser sees one origin.

The stack binds to loopback by default because it mounts the Docker socket. Opening it to a network is a deliberate choice: `BIND_HOST`, `WEB_PORT`, `API_PORT` and `CORS_ORIGINS` are the controls.

## Layout

| Directory | Purpose |
|-----------|---------|
| `frontend/` | React + Vite + TypeScript designer and analytics UI |
| `backend/` | FastAPI API, lab deployment, measurement and model serving |
| `docs/` | Algorithm flowcharts |
| `scripts/` | Theme and contrast utilities |

## Frontend

```bash
cd frontend
npm ci
npm run dev
npm run lint
npm run build
```

Harnesses under `frontend/.harness/` mount the real components against a running backend. See `frontend/.harness/README.md`.

## Backend

```bash
cd backend
source venv/bin/activate
uvicorn main:app --reload --port 8000
python test_training.py
python test_host_networks.py
```

`python` is not on PATH in this environment; use `backend/venv/bin/python`.

## Models

The API reports held-out accuracy and confusion matrices for both learned routing models at `GET /api/dataset`. Only rows measured in the lab are used for evaluation.

- Random Forest: congestion classifier that contributes a quality term to route ranking.
- DQN: small neural Q-network that scores candidate paths from measured link conditions.

Both are baseline models for comparison. The live lab remains the authority on what packets actually do.

## Safety notes

The lab must never claim the machine's own network. Docker turns every bridge subnet into a host route with metric 0, which can take the machine offline. The allocator reads the host's routes and skips those ranges.

If a lab bridge has already broken networking:

```bash
./start.sh --doctor
./start.sh --reseat
```

The doctor removes the conflicting lab network and renews the DHCP lease. Fixing only the route is not enough: the machine can remain associated with no address.

Do not restart a configured lab. Docker may hand interfaces back in a different order, leaving FRR configured against the wrong links. Re-apply the configuration instead:

```bash
./start.sh --reapply
```

## API highlights

| Method | Path | Purpose |
|--------|------|---------|
| POST | `/api/lab/plan` | Resolve addresses without touching Docker |
| POST | `/api/lab/deploy` | Deploy the drawn topology |
| GET | `/api/lab/deploy` | Deployment state and drift |
| POST | `/api/lab/deploy/teardown` | Remove the generated lab |
| POST | `/api/lab/reapply` | Re-apply OSPF config to the running lab |
| GET | `/api/lab/status` | Discover devices and links |
| POST | `/api/analytics/live` | Measure OSPF, Random Forest and DQN for one pair |
| POST | `/api/lab/route` | Apply or revert a chosen path |
| GET | `/api/dataset` | Training-set statistics and held-out model scores |
| POST | `/api/dataset/collect` | Collect measured training rows |

Accounts use `backend/auth.db`; training data uses `backend/training_data.db`. Both are gitignored.
