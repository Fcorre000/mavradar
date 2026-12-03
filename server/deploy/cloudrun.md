# Deploying the server to Cloud Run (S7)

How to set up the ingest service on Cloud Run from nothing, and how to redeploy it. The Cloud Tasks queue, the two Cloud Scheduler jobs and the end-to-end check are in [scheduler.md](scheduler.md); do this file first.

Run everything from the repo root, with `gcloud` logged in as a project owner.

What this builds (blueprint D5, 09 S7):
- one Cloud Run service, `mavradar`, in `us-central1`
- request-based billing, min and max instances 1, 1 vCPU, 512 MiB
- it runs as its own service account, and reaches Firestore and FCM through it, with no key file
- node key hashes live in Secret Manager

It starts safe. FCM dry run is on and every crossing is log-only, so nothing can reach a phone until someone changes both settings on purpose (see [Going live](#going-live-not-part-of-s7)).

## Shell variables

Every block below uses these. None of them is secret.

```bash
PROJECT=mavradar-4a74a
REGION=us-central1
gcloud config set project $PROJECT
PROJECT_NUMBER=$(gcloud projects describe $PROJECT --format='value(projectNumber)')
SERVER_SA=mavradar-server@$PROJECT.iam.gserviceaccount.com
SCHEDULER_SA=mavradar-scheduler@$PROJECT.iam.gserviceaccount.com
BUILD_SA=mavradar-build@$PROJECT.iam.gserviceaccount.com
# Cloud Run's deterministic URL. It's known before the first deploy, so it can go in the settings.
URL=https://mavradar-$PROJECT_NUMBER.$REGION.run.app
```

## 1. The budget alert (once)

Billing is already on for the project (Blaze). Add the budget alert from Amendment 002, item 9, in the console:
1. Open Billing, then Budgets & alerts, then Create budget.
2. Scope it to this project, with $10 a month.
3. Set alerts at 50%, 90% and 100%.

D5 estimates the always-warm instance at about $5 a month after the free tier, and at most $9.86. So the 90% alert can fire in a normal month.

## 2. APIs (once)

```bash
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  cloudtasks.googleapis.com cloudscheduler.googleapis.com secretmanager.googleapis.com
```

Firestore and FCM are already on.

## 3. Service accounts (once)

Three accounts, each with only what it needs.

| Account | What it does | Access |
|---|---|---|
| `mavradar-server` | Runs the service | Firestore read and write, sending FCM messages, creating Cloud Tasks, reading the node secret (step 4), and acting as `mavradar-scheduler` so the tasks it creates carry that account's token |
| `mavradar-scheduler` | Signs the identity token on every `/tasks/*` call from Cloud Tasks and Cloud Scheduler | None. The server checks the token itself |
| `mavradar-build` | Builds the image from `server/` | Cloud Run Builder |

```bash
gcloud iam service-accounts create mavradar-server --display-name="MavRadar server"
gcloud iam service-accounts create mavradar-scheduler --display-name="MavRadar tasks and scheduler"
gcloud iam service-accounts create mavradar-build --display-name="MavRadar image build"

for role in roles/datastore.user roles/firebasecloudmessaging.admin roles/cloudtasks.enqueuer; do
  gcloud projects add-iam-policy-binding $PROJECT --member=serviceAccount:$SERVER_SA --role=$role --condition=None
done
gcloud projects add-iam-policy-binding $PROJECT --member=serviceAccount:$BUILD_SA --role=roles/run.builder --condition=None

# A task carrying mavradar-scheduler's token needs "act as" on that account twice: by the server,
# which creates the task, and by the Cloud Tasks service agent, which mints the token.
for member in serviceAccount:$SERVER_SA serviceAccount:service-$PROJECT_NUMBER@gcp-sa-cloudtasks.iam.gserviceaccount.com; do
  gcloud iam service-accounts add-iam-policy-binding $SCHEDULER_SA --member=$member --role=roles/iam.serviceAccountUser
done
```

If gcloud says the Cloud Tasks service agent doesn't exist, give the API from step 2 a minute and run the last loop again.

There's no Cloud Run Invoker role anywhere, because the service accepts unauthenticated calls:
- The nodes can't carry Google identity tokens. They sign in with their key, in the `X-Node-Key` header.
- Every `/tasks/*` route checks the Google-signed token itself: it must be addressed to `MAVRADAR_SERVICE_URL` and signed by `MAVRADAR_SCHEDULER_SA_EMAIL` (`verify_scheduler()` in `app/api/deps.py`). If either setting is missing, every call is refused.

## 4. Node keys in Secret Manager

Each node has its own key. The node keeps the raw key in its own `.env`; the server only holds the key's hash, in `MAVRADAR_NODES`, kept as a secret.

```bash
(cd server && uv run python -m scripts.new_node_key)
```

That prints the key, which goes on the node only, and its hash. Put the hash in the secret, under the node's `MAVRADAR_NODE_ID`:

```bash
printf '%s' '{"node-a": {"key_hash": "<hash>", "crossing_id": "794980D"}}' \
  | gcloud secrets create mavradar-nodes --data-file=-
gcloud secrets add-iam-policy-binding mavradar-nodes \
  --member=serviceAccount:$SERVER_SA --role=roles/secretmanager.secretAccessor
```

To add or revoke a node later:
1. Write the whole JSON again as a new version: `gcloud secrets versions add mavradar-nodes --data-file=-`.
2. Start a new revision, so the server reads it: `gcloud run services update mavradar --region $REGION --update-secrets=MAVRADAR_NODES=mavradar-nodes:latest`. The running instance read the secret when it started, and keeps the old value until a new revision replaces it.
3. Disable the version that held a revoked key: `gcloud secrets versions disable <version> --secret=mavradar-nodes`.

## 5. Deploy (the first time and every time)

From the repo root, on a clean checkout of `main`:

```bash
gcloud run deploy mavradar --source server --region $REGION \
  --service-account $SERVER_SA \
  --build-service-account projects/$PROJECT/serviceAccounts/$BUILD_SA \
  --min-instances 1 --max-instances 1 --cpu 1 --memory 512Mi \
  --cpu-throttling --cpu-boost --allow-unauthenticated \
  --update-secrets MAVRADAR_NODES=mavradar-nodes:latest \
  --update-env-vars MAVRADAR_VERSION=$(git rev-parse --short HEAD),MAVRADAR_SERVICE_URL=$URL,MAVRADAR_SCHEDULER_SA_EMAIL=$SCHEDULER_SA
```

What the flags do:
- `--source server` builds `server/Dockerfile` in Cloud Build. `server/.gcloudignore` keeps `.env`, `.venv` and the tests out of the upload. The first deploy offers to create an Artifact Registry repository (`cloud-run-source-deploy`); say yes.
- `--min-instances 1 --max-instances 1` keeps one warm instance, and only one, because the server's state lives in memory (blueprint 08, section 5).
- `--cpu-throttling` is request-based billing: CPU only while a request runs (D5). It's the default, but stated so it can't drift. `--cpu-boost` makes new revisions start faster.
- `--update-...` rather than `--set-...` keeps any setting changed later, like the alert modes, through every redeploy.

Check it:

```bash
curl -s $URL/health                                                        # {"status":"ok","version":"<sha>"}
curl -s -o /dev/null -w '%{http_code}\n' -X POST $URL/tasks/check-nodes   # 401: no scheduler token
curl -s -o /dev/null -w '%{http_code}\n' -X POST $URL/tasks/check-nodes -H 'Authorization: Bearer nope'   # 401
gcloud run services logs read mavradar --region $REGION --limit 30
```

If `$URL` doesn't answer, compare it with the URL the deploy printed. If they differ, use the printed one for `URL`, and redeploy so `MAVRADAR_SERVICE_URL` matches.

Then set up the queue and the timers in [scheduler.md](scheduler.md).

## Changing a setting

Settings are environment variables (see `server/.env.example`). Change one without a rebuild:

```bash
gcloud run services update mavradar --region $REGION --update-env-vars MAVRADAR_FCM_DRY_RUN=true
```

JSON values contain commas, which gcloud would split on, so give it another separator first: `--update-env-vars '^;^MAVRADAR_ALERT_MODES={"794980D": "blockedAndCleared"}'`.

## Going live (not part of S7)

Real alerts take three changes, each made on purpose:
1. The node stops sending log-only events: set `MAVRADAR_NODE_LOG_ONLY=false` in the Pi's `.env`. If the setting is left out, the node stays log-only.
2. Cooper St's alert mode becomes `blockedAndCleared` (`MAVRADAR_ALERT_MODES`). Approaching stays off while there is one node, per OQ19.
3. `MAVRADAR_FCM_DRY_RUN=false`.

Do it only after the node has run log-only at the crossing for a while and the check in [scheduler.md](scheduler.md) has passed. From then on every push on `train-alerts` reaches real phones, and that channel must only ever carry a real train (CLAUDE.md, hard rules).
