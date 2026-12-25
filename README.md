# Flask and MongoDB on Kubernetes

[![CI](https://github.com/ankush-48/Containerized-Flask-REST-API-with-Kubernetes-MongoDB/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ankush-48/Containerized-Flask-REST-API-with-Kubernetes-MongoDB/actions/workflows/ci.yml)

A small task API whose real subject is **running a service properly on Kubernetes**: deploying without dropped
requests, surviving the loss of the database pod, scaling on load, and giving every part only the access it needs.

Those are easy to claim in a README, so every push to `main` creates a three-node cluster in CI and tests them:

| Promise                                | How [`scripts/cluster_test.sh`](scripts/cluster_test.sh) checks it                      |
| -------------------------------------- | --------------------------------------------------------------------------------------- |
| A rollout drops no requests            | Restarts the API while a client keeps calling it. One failed request fails the build    |
| Data outlives the database pod         | Stores a task, deletes the MongoDB pod, waits for a new one and reads the task back      |
| Only the API can reach the database    | Starts another pod in the same namespace, which must fail to connect                     |
| Nothing runs as root                   | The namespace enforces the `restricted` Pod Security Standard, so such pods are rejected |
| The autoscaler works                   | Waits until it reports real CPU use                                                      |

## Quick start

**Docker Compose**, with Docker and Python 3.11 or newer:

```sh
git clone https://github.com/ankush-48/Containerized-Flask-REST-API-with-Kubernetes-MongoDB.git
cd Containerized-Flask-REST-API-with-Kubernetes-MongoDB
python -m scripts.make_secrets    # random passwords, in files Git ignores
docker compose up --build --detach --wait
python -m scripts.smoke           # creates, changes, lists and deletes a task
```

**Kubernetes**, with [kind](https://kind.sigs.k8s.io/) and kubectl as well. This one command creates the cluster,
deploys and runs every check above, and leaves the API at <http://localhost:8080>:

```sh
bash scripts/cluster_test.sh
kind delete cluster --name task-api    # when you are done
```

<details>
<summary>On Minikube, step by step</summary>

```sh
minikube start --cni calico            # a network plugin that enforces network policies
minikube addons enable metrics-server
python -m scripts.make_secrets
minikube image build -t task-api:local .
kubectl apply -k deploy/local
kubectl -n task-api rollout status deployment/task-api
minikube service task-api -n task-api --url
```

CI tests kind, not Minikube.

</details>

## Architecture

```mermaid
flowchart LR
    U[Client] -->|node port| S[Service]
    subgraph ns [Namespace: restricted, traffic denied by default]
        S --> A1[API pod]
        S --> A2[API pod]
        H[Autoscaler<br/>2 to 6 pods] -.-> A1
        H -.-> A2
        A1 --> DB[(MongoDB<br/>StatefulSet)]
        A2 --> DB
        DB --- V[Persistent volume]
        O[Any other pod] -. blocked .-x DB
    end
    P[Prometheus] -.->|port 9100| A1
```

| Path                         | Responsibility                                                              |
| ---------------------------- | --------------------------------------------------------------------------- |
| `src/task_api/routes.py`     | HTTP: parse with Pydantic, check the token, call the repository             |
| `src/task_api/repository.py` | The only code that knows MongoDB: queries, indexes, retries, error mapping  |
| `src/task_api/app.py`        | Request ids, rate limit, one error format, logs and metrics                 |
| `deploy/base`                | Kubernetes manifests that fit any cluster                                   |
| `deploy/local`               | What differs on a laptop: node port, local image, generated secrets         |

## Why I built it this way

| Decision                                                  | Reason                                                                                                              | What it costs                                                                 |
| --------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------- |
| Liveness ignores the database, readiness checks it        | If MongoDB is down, restarting every API pod makes things worse. They should only stop receiving traffic            | A pod with a broken connection pool is not restarted automatically            |
| Pods wait 5 seconds before shutting down                  | The cluster keeps routing to a pod briefly after telling it to stop. Exiting at once drops those requests           | Rollouts take a little longer                                                 |
| No replica count in the Deployment                        | The autoscaler owns that number. Stating it too would reset the scale on every deploy                               | You have to look at the autoscaler to see it                                  |
| One Gunicorn process with threads per pod                 | Kubernetes already scales processes, and one process keeps metrics and memory limits simple                         | A pod uses about one CPU core at most                                         |
| The API's database user can only read and write its data  | A leaked API password does not give away the server. The API pod never receives the root password                   | One setup script                                                              |
| Changes need the version you read (`If-Match`)            | Two people editing the same task cannot silently overwrite each other                                               | Clients read before they write                                                |
| `Idempotency-Key` with a unique index                     | A client that lost the reply can retry safely, even if both attempts arrive together on different pods              | One more index                                                                |
| Cursor pages instead of page numbers                      | Later pages stay as fast as the first, and new tasks do not shift the rows between pages                            | No jumping to page 50                                                         |
| Kustomize instead of Helm                                 | There is one application and little to vary. Plain manifests are easier to read and check                           | No packaged releases or built-in rollback history                             |

## API

Changing anything needs `Authorization: Bearer <API_TOKEN>`; reading does not. Errors always look like
`{"error": {"code", "message", "requestId"}}`, and the request id is also in the `X-Request-Id` header and the logs.

| Method and path            | Purpose                                                              | Notable replies                                 |
| -------------------------- | -------------------------------------------------------------------- | ----------------------------------------------- |
| `POST /api/v1/tasks`       | Create. Accepts an `Idempotency-Key`                                 | 201; 200 for a repeat; 409 key used differently |
| `GET /api/v1/tasks`        | List, newest first: `status`, `priority`, `limit`, `cursor`          | 422 for a wrong filter                          |
| `GET /api/v1/tasks/<id>`   | Read one. The version is in `ETag`                                   | 404                                             |
| `PATCH /api/v1/tasks/<id>` | Change the fields you send. Needs `If-Match`                         | 412 someone was faster; 428 header missing      |
| `DELETE /api/v1/tasks/<id>` | Delete                                                              | 204                                             |
| `GET /health`, `/ready`    | Process is up; database is reachable                                 | 503                                             |
| `GET :9100/metrics`        | Prometheus: requests and latency by route, on a port the Service does not publish |                                    |

```sh
TOKEN=$(sed -n 's/^API_TOKEN=//p' .env)

curl -X POST http://localhost:8000/api/v1/tasks \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: first-task' -d '{"title":"Learn Kubernetes","priority":"high"}'

curl 'http://localhost:8000/api/v1/tasks?status=todo&limit=10'
```

A task has `title`, `description`, `status` (`todo`, `doing`, `done`), `priority` (`low`, `medium`, `high`) and `dueOn`.

## Performance

`python -m scripts.bench`: 300 calls each, 10,000 stored tasks, on a Windows 11 laptop. The calls go straight into the
app, so they include validation and MongoDB but no web server or network.

| Operation                       | p50    | p95    |
| ------------------------------- | ------ | ------ |
| Read one task                   | 0.8 ms | 1.5 ms |
| List 20 by status               | 1.4 ms | 2.7 ms |
| List 20, starting from a cursor | 1.2 ms | 2.0 ms |
| Create, with an idempotency key | 0.9 ms | 1.5 ms |
| Update, with a version check    | 1.0 ms | 1.7 ms |

### What would break first

1. **MongoDB is a single pod.** If it moves, the API answers 503 until it is back, usually well under a minute. A real
   deployment needs a three-member replica set, through the MongoDB operator or a managed service, plus backups.
2. **The rate limit counts per pod.** Six pods allow six times the limit. A shared Redis store fixes that.
3. **The database becomes the bottleneck before the API does.** Beyond a few pods, more of them mostly add
   connections. Read replicas or a cache come next.
4. **There is one shared token.** Several clients need their own identities, for example OAuth through an API gateway.
5. **Traffic is plain HTTP.** In a public cluster, an ingress with TLS belongs in front of the Service.

## Testing

```sh
pip install -r requirements/app.txt -r requirements/dev.txt
docker run --rm -d -p 27017:27017 mongo:8.0
ruff check . && mypy && pytest --cov
```

The 40 tests use a real MongoDB and cover 99% of the code. They include simultaneous edits and retries, lost database
replies, pages that change while being read, and a database that is down. CI also audits the dependencies, tests the
Compose stack and runs the cluster checks above.

To run the API without a container, set `API_TOKEN` and use
`PYTHONPATH=src flask --app task_api.wsgi run --port 8000`. [`.env.example`](.env.example) lists every setting.

## Deployment

The interesting part of this project is the cluster, so it is not hosted anywhere; the CI run is the live proof. To use
a cloud cluster (EKS, GKE or AKS), push the image to a registry, copy `deploy/local` to a new overlay, replace the node
port with an ingress and take secrets from the provider's secret store.

Passwords are read by MongoDB only when its volume is empty. Changing them later means changing them in the database
too, or deleting the volume.

[Screenshots of the first version on Minikube](docs/v1-screenshots) are kept for reference.
