# After setup: what to say while metrics arrive, then find your way around

Open this once `scripts/gcp.py metrics` has run. It holds what to tell the user while the first
metrics are still propagating, and the catalog of links worth sharing when the setup is done.

## While metrics propagate

When the metrics check reports no series yet, do **not** draw a chart —
anything drawn now would be fabricated, not from the user's data, and it reads as confirmation that
metrics are flowing when they have not arrived yet. Tell the user plainly:

- GCP metrics typically arrive within 5-10 minutes of registration; nothing is wrong yet.
- **GCP Integration tile**: `<APP_BASE>/integrations/google-cloud-platform` — verify the integration
  is active.
- **Metrics Explorer**: `<APP_BASE>/metric/explorer?exp_metric=gcp.gce.instance.cpu.utilization` —
  watch for the first datapoints.
- If data still has not arrived after that window, the usual causes are: no Compute Engine
  instances in the monitored projects, a project not in monitoring scope, or the wrong project id.

Re-run `python3 -I -B scripts/gcp.py metrics --project <MONITORED_PROJECT_ID>` after the window — and
only chart from the real data it prints.

## Post-setup links

Confirm to the user that their integration is configured and data will appear shortly. All links use
`DD_SITE` - construct them as `<APP_BASE>/...`.

- **GCP Integration tile**: `<APP_BASE>/integrations/google-cloud-platform` - access the pre-built dashboard and verify the integration is active.
- **Metrics Explorer**: `<APP_BASE>/metric/explorer?exp_metric=gcp.gce.instance.cpu.utilization` - confirm data is flowing.
- Each GCP sub-integration (Cloud SQL, Cloud Run, Pub/Sub, GKE, etc.) has its own dashboard that activates automatically when metrics for that service are detected.

**Recommended Monitors** - suggest creating monitors for common GCP health signals at `<APP_BASE>/monitors/create`:
- Compute Engine CPU exceeding a threshold
- Cloud SQL connection counts approaching limits
- GKE nodes entering NotReady state
- Pub/Sub dead-letter queue growth

**If resource collection was enabled:**
- **Resource Catalog**: `<APP_BASE>/infrastructure/catalog` - browse Compute instances, Cloud SQL databases, GKE clusters, and more.
- **Infrastructure Map**: `<APP_BASE>/infrastructure/map` - visualize GCP infrastructure.

**Explore more Datadog products:**
- **Log Management**: `<APP_BASE>/logs` - stream GCP logs for centralized search and alerting. Setup: https://docs.datadoghq.com/integrations/google_cloud_platform/#log-collection
- **APM & Traces**: `<APP_BASE>/apm/getting-started` - distributed tracing for applications on Cloud Run, GKE, or Compute Engine.
- **Notebooks**: `<APP_BASE>/notebook` - shareable investigations combining metrics, logs, and events.
