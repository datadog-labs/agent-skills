# After the user deploys: show the data arriving

The skill never deploys, so the report can't show data. End the report with an offer ("Once you've deployed and sent some traffic (or run the job), ask me and I'll show you the data arriving in Datadog"), and run this when the user says they've deployed. It's read-only: it queries Datadog and changes nothing.

## 1. Pick a way to query Datadog

Use the first that works, against the org and site you verified in `credentials.md`:

1. **The Datadog MCP server**, if its tools are connected (span, log, and metric tools such as `search_datadog_spans`, `search_datadog_logs`, `get_datadog_metric`).
2. **`pup`**: run `pup auth status` to find out, rather than assuming it isn't there (it fails with "command not found" if it isn't installed). If it's signed in to that site, use it. Check a command's exact flags with `pup <command> --help` (for example `pup metrics query --help`) before running it.
3. **Neither:** say plainly that you can't query Datadog from here, give the links in step 5, and offer to install `pup` (`brew tap datadog-labs/pack && brew install datadog-labs/pack/pup`, or `npm install -g @datadog/pup`) and run `pup auth login`, but only with the user's agreement: both change their machine, and the login opens a browser. Don't show the preview chart in this case: without a query you don't know whether data has arrived.

Never print an API or application key, and never pass one on a command line: either would leave it in the transcript or the shell history. That includes `env` or `printenv` output: to check whether a key is set, test for it without printing it (`[ -n "$DD_API_KEY" ] && echo set || echo unset`). You don't need the keys for this check: the MCP server and `pup` bring their own sign-in.

## 2. Look for data from the last 15 minutes

`<SERVICE>` is the `DD_SERVICE` you set, or the Cloud Run service, function, or job name.

- **Traces:** spans with `service:<SERVICE>` (`pup traces search --query="service:<SERVICE>" --from=15m`). Jobs send spans only if the job's code is traced; look at logs for them.
- **Logs:** `service:<SERVICE>` (`pup logs search --query="service:<SERVICE>" --from=15m`).

Query once. Data usually takes 2-5 minutes to show up after the first request, so an empty result soon after a deploy is normal: don't loop on it.

## 3. Show it

If you couldn't query Datadog (step 1, "Neither"), skip this step: go to step 5, and with the links, offer to install `pup`.

Chart one metric over the last 15 minutes:

`avg:trace.<SPAN_NAME>{service:<SERVICE>}`, the latency distribution the tracer computes for the service's entry spans (per-request latency, in seconds), so it needs no cloud integration. Not `trace.<SPAN_NAME>.duration`: that's the total time across spans, so its average moves with request volume. `<SPAN_NAME>` is the operation name of the service's top-level spans from step 2 (for example `flask.request`, `express.request`, `aspnet_core.request`, `servlet.request`, `http.request`); it depends on the framework, so read it from the spans rather than assuming `http.request`. If span search returned nothing, still query the metric before concluding nothing arrived: span search only covers indexed spans, and retention filters can leave them out while trace metrics still arrive. Take `<SPAN_NAME>` from the app's framework in that case (the one you instrumented: Flask → `flask.request`, Express → `express.request`, ASP.NET Core → `aspnet_core.request`, Go `net/http` → `http.request`, …). If the metric has no points either, show the preview.

**If the metric has points**, always draw the chart, even when spans or logs are missing (a sentence saying data arrived isn't the same as showing it): an ASCII line chart from the points in a box: the metric name and `<SERVICE>` as the title, the Y axis scaled to the actual min and max (the metric reports seconds: label the axis in ms), box-drawing characters for the line, about 50 columns wide. Under it, one line with what else arrived: span count and top resources (for example `GET /orders`), log lines, errors, and the latest timestamp.

**If you queried and nothing has arrived yet**, show this preview instead, labeled as a preview so it can't be mistaken for their data, and offer to check again in a few minutes:

    ┌──────────────────────────────────────────────────────────┐
    │  trace.<SPAN_NAME>  (preview)                            │
    │                                                          │
    │  200ms ┤                                     ╭──╮        │
    │  150ms ┤                 ╭───╮            ╭──╯  ╰─       │
    │  100ms ┤           ╭─────╯   ╰──╮    ╭────╯              │
    │   50ms ┤   ╭───────╯            ╰────╯                   │
    │    0ms ┼───╯                                             │
    │        └────────────────────────────────────────────     │
    │                                                          │
    │  Metrics are on their way — check back in a few minutes  │
    └──────────────────────────────────────────────────────────┘

Then confirm what's instrumented and that data will appear shortly.

## 4. Still nothing on a second check

If the user asks again, run steps 1 and 2 again first (`pup auth status`, then the queries): data may have arrived since. If there's still none 10 minutes after they sent traffic, check, in order, and tell them what you found:

- the service received traffic (or the job ran) since the deploy;
- the deployed workload has the collector. A service or function: `gcloud run services describe <name> --region <region> --format='value(spec.template.spec.containers[].name)'`; a job: `gcloud run jobs describe <name> --region <region> --format='value(spec.template.spec.template.spec.containers[].name)'`. With the sidecar, look for `datadog-sidecar`; In-Container (always the case for jobs), check the image's entrypoint is `datadog-init` and that no command / args override on the deployed workload replaces it;
- `DD_SITE` on the revision matches the site you're querying, and the runtime service account can read the API key secret;
- the collector's logs in Cloud Logging for key or site errors: `resource.labels.container_name="datadog-sidecar"` with the sidecar, or the app container's own logs In-Container.

## 5. Links

- Serverless view: `<app URL>/functions`, every Cloud Run service, function, and job
- APM service page: `<app URL>/apm/services/<SERVICE>`, and the service map: `<app URL>/apm/map`
- Logs: `<app URL>/logs?query=service%3A<SERVICE>`
- Monitors: `<app URL>/monitors/create`, to alert on errors, latency, or cold starts
- Dashboards: `<app URL>/dashboard/lists`
