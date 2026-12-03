# Cloud Tasks, Cloud Scheduler and the end-to-end check (S7)

The server has no CPU between requests, so its timers are requests too (blueprint D5):
- **Cloud Tasks queue `blockage-checks`:** the server adds three named tasks per blockage, at 1, 3 and 5 minutes, each calling `POST /tasks/blockage-check` (SD4).
- **Two Cloud Scheduler jobs, every minute:** `POST /tasks/check-nodes`, the offline check (SD6), and `POST /tasks/sync-devices`, the follower sync (SD8).

All of these calls carry an identity token signed by `mavradar-scheduler` and addressed to the service URL. Both must match the service's `MAVRADAR_SCHEDULER_SA_EMAIL` and `MAVRADAR_SERVICE_URL`, or every call is refused.

Do [cloudrun.md](cloudrun.md) first. The commands below use its shell variables.

## 1. The queue (once)

```bash
gcloud tasks queues create blockage-checks --location $REGION \
  --max-attempts 5 --min-backoff 5s --max-backoff 60s --max-retry-duration 300s
```

A check that fails (the server answers 503 when a save fails) is retried within seconds, a few times. A check that never runs is made up by the next one: a phone due "blocked" at 1 minute still gets it from the 3-minute check. The name and location match the server's defaults (`MAVRADAR_TASKS_QUEUE`, `MAVRADAR_TASKS_LOCATION`).

## 2. The two jobs (once)

```bash
for job in check-nodes sync-devices; do
  gcloud scheduler jobs create http mavradar-$job --location $REGION \
    --schedule '* * * * *' --http-method POST --uri $URL/tasks/$job \
    --oidc-service-account-email $SCHEDULER_SA --oidc-token-audience $URL \
    --attempt-deadline 60s
done
```

A failed run isn't retried; the next minute's run covers it. Cloud Scheduler gives 3 free jobs per billing account, and this uses 2.

After two minutes, check the console: Cloud Scheduler should show each job's last run as a success, and the service's logs should show `POST /tasks/check-nodes` and `POST /tasks/sync-devices` answered with 200:

```bash
gcloud run services logs read mavradar --region $REGION --limit 30
```

A 401 or 403 there means the token's audience or account doesn't match the service's settings.

## 3. The end-to-end check (S7's definition of done)

This shows that a deployed instance:
- takes an event sent from a laptop
- writes Firestore
- schedules the blockage checks in Cloud Tasks
- sends an FCM dry-run push, both from a check and from a clear

It uses a test node on a made-up crossing, `000000T`, so nothing fake reaches Cooper St's history. The only follower is your own phone, running the dev build.

**Run it only while dry run is on, which is the default.** In dry run, FCM checks each message and delivers nothing. Your phone shows no notification, and the `train-alerts` channel is never touched.

Before you start, check the phone:
- **Open the Android dev build first,** so its device document has a current push token. FCM reports a stale token as dead (`dead: 1` in `alerts`), and the server then deletes that device document, as it should. A reinstall gives the app a new token. iOS can't do this test yet: it has no FCM token until Amendment 003, section 5.2 is settled.
- **Check its alert types:** `blocked` must be on, and `cleared` too if you want to see the cleared push.

**a) Add a test node, and turn alerts on for the test crossing only.**

```bash
(cd server && uv run python -m scripts.new_node_key)    # TEST_KEY is the key; the hash goes below
printf '%s' '{"node-a": {"key_hash": "<real hash>", "crossing_id": "794980D"}, "node-test": {"key_hash": "<test hash>", "crossing_id": "000000T"}}' \
  | gcloud secrets versions add mavradar-nodes --data-file=-
gcloud run services update mavradar --region $REGION \
  --update-secrets MAVRADAR_NODES=mavradar-nodes:latest \
  --update-env-vars '^;^MAVRADAR_ALERT_MODES={"000000T": "blockedAndCleared"}'
```

**b) Follow the test crossing from your phone.**
1. In the Firebase console, open `devices/<your push token>`. The dev build wrote it when it registered.
2. Add `000000T` to `subscriptions`.
3. Set `updatedAt` to now. The sync only reads documents whose `updatedAt` moved.

Don't change settings in the app until step e, because the app rewrites this document when they change.

Then **wait two minutes**:
- The `sync-devices` job picks up the follow.
- The offline check marks the test node offline, since it never sends a heartbeat. That's expected, but it has to happen before the blockage starts: if it happened during the blockage, the crossing would turn sensorOffline and the checks would rightly do nothing.

**c) Start a blockage.**

```bash
TEST_KEY=<the test node's key>
event() {
  curl -s -o /dev/null -w '%{http_code}\n' -X POST $URL/events \
    -H "X-Node-Key: $TEST_KEY" -H 'Content-Type: application/json' \
    -d "{\"schemaVersion\": 1, \"eventId\": \"$(uuidgen | tr A-Z a-z)\", \"nodeId\": \"node-test\", \"crossingId\": \"000000T\", \"fromState\": \"$1\", \"toState\": \"$2\", \"occurredAt\": \"$(date -u +%Y-%m-%dT%H:%M:%S.000Z)\", \"logOnly\": false}"
}
event clear blocked                                           # 200
gcloud tasks list --queue blockage-checks --location $REGION  # three tasks: the 1, 3 and 5 minute checks
```

**d) Wait about 75 seconds.** The 1-minute check sends "blocked". Firestore's `alerts` collection should get a record with:
- `crossingId: 000000T`
- `kind: blocked`
- `channel: train-alerts`
- `delivered: 1`

If your phone's minimum blockage time (`minBlockMin`) is 3 or 5, that record comes from the 3- or 5-minute check instead.

**e) End it.**

```bash
event blocked clear    # 200
```

Then check Firestore:
- `alerts` gets a `kind: cleared` record with `delivered: 1`.
- `crossings/000000T` shows `clear`.
- `crossings/000000T/events` holds one blockage.

The 3- and 5-minute checks still arrive later and do nothing.

**f) Clean up.**
1. In the console, take `000000T` out of your device's `subscriptions`, and set `updatedAt` to now.
2. Remove the test node and the test alert mode. Write the secret again without `node-test`, then start a new revision:

   ```bash
   printf '%s' '{"node-a": {"key_hash": "<real hash>", "crossing_id": "794980D"}}' \
     | gcloud secrets versions add mavradar-nodes --data-file=-
   gcloud run services update mavradar --region $REGION \
     --update-secrets MAVRADAR_NODES=mavradar-nodes:latest --remove-env-vars MAVRADAR_ALERT_MODES
   ```

3. Disable the secret version that held the test key, so it can't come back: `gcloud secrets versions list mavradar-nodes`, then `gcloud secrets versions disable <version> --secret=mavradar-nodes`.
4. Delete the test documents:

   ```bash
   firebase firestore:delete crossings/000000T --recursive --project $PROJECT
   firebase firestore:delete nodes/node-test --project $PROJECT
   ```

   The `crossingEvents` and `alerts` entries for `000000T` are server-only logs that the app never reads. Filter them out by `crossingId`, or delete them in the console.

S7 is done once this check has passed:
- the scheduler jobs answer 200
- `/tasks/*` without a token answers 401 (cloudrun.md, step 5)
- `git grep` finds no key, hash or token in the repo
