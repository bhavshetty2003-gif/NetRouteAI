# NetRouteAI

Draw a network, deploy it as a real Docker/FRR lab, and see how OSPF and two learned models route packets.

The canvas is the source of truth. The backend assigns addresses, writes the router configuration, and measures the running containers.

## What you can do

- Draw routers, switches, PCs and links.
- Plan addresses and OSPF costs without Docker.
- Deploy the drawing as a live lab.
- Measure delay, loss, throughput and convergence.
- Compare OSPF, Random Forest and a neural Q-network scorer.
- Steer traffic along a chosen path.

## Start it

```bash
./start.sh              # API on :8000, UI on :3000
./start.sh --lab        # also deploy a lab if none is running
./start.sh --status
./start.sh --stop
```

Open <http://localhost:3000>. A first deploy waits for OSPF to learn the whole topology, including routes between areas, so it can take a couple of minutes. Areas that do not touch area 0 are joined with OSPF virtual links automatically.

To run everything in containers:

```bash
docker compose up -d --build
```

Open <http://localhost>. Use `BIND_HOST=0.0.0.0 docker compose up -d --build` only if you want the app reachable from your network.

## Layout

| Directory | Purpose |
|-----------|---------|
| `frontend/` | React designer and analytics UI |
| `backend/` | FastAPI service, lab deployment and measurements |

Frontend checks live in `frontend/.harness/`. Backend checks are `test_training.py` and `test_host_networks.py`.

## Frontend

```bash
cd frontend
npm ci
npm run dev
npm run lint
npm run build
```

## Backend

```bash
cd backend
venv/bin/python -m uvicorn main:app --reload --port 8000
venv/bin/python test_training.py
venv/bin/python test_host_networks.py
```

## Models

`GET /api/dataset` reports held-out scores for both models. Training and evaluation use measured lab rows only; synthetic rows are gone. Canvas devices carry no invented hardware facts (MAC, model, OS, uptime), and candidate-path metrics that cannot be observed are shown as `—` rather than filled with defaults.

Live routing uses rows collected from the exact running topology. The fingerprint includes router IDs, areas, transit links, costs and link areas, so `R1` and `R2` in one drawing are not the same network as `R1` and `R2` in another. Older rows without a fingerprint still appear in global statistics but do not train a live topology's models.

These models are for comparison. The running lab shows what packets actually do.

## Safety

The lab never uses the machine's own network. Docker gives bridge subnets host routes with metric 0, which can break networking. The allocator reads the host routes and avoids them.

If a lab bridge has already broken networking:

```bash
./start.sh --doctor
./start.sh --reseat
```

Do not restart a configured lab; Docker may return interfaces in a different order. Re-apply the configuration instead:

```bash
./start.sh --reapply
```

## Main API routes

| Method | Path | Purpose |
|--------|------|---------|
| POST | `/api/lab/plan` | Resolve addresses without Docker |
| POST | `/api/lab/deploy` | Deploy the drawing |
| GET | `/api/lab/deploy` | Deployment state and drift |
| POST | `/api/lab/deploy/teardown` | Remove the lab |
| POST | `/api/lab/reapply` | Re-apply OSPF configuration |
| GET | `/api/lab/status` | Discover devices and links |
| POST | `/api/analytics/live` | Measure OSPF, Random Forest and Q-network for one pair |
| POST | `/api/lab/route` | Apply or revert a chosen path |
| GET | `/api/dataset` | Dataset statistics and held-out scores |
| POST | `/api/dataset/collect` | Collect measured training rows |

Accounts live in `backend/auth.db`; measurements live in `backend/training_data.db`. Both are gitignored.
