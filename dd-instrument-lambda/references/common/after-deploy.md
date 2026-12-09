# After the user deploys: show the data arriving

The skill never deploys, so the report can't show data. End the report with an offer ("Once you've deployed and invoked the function, ask me and I'll show you the data arriving in Datadog"), and run this when the user says they've deployed. It's read-only: it queries Datadog and changes nothing.

## 1. Pick a way to query Datadog

Use the first that works, against the org and site you verified in `credentials.md`:

1. **The Datadog MCP server**, if its tools are connected (span, log, and metric tools such as `search_datadog_spans`, `search_datadog_logs`, `get_datadog_metric`).
2. **`pup`**: run `pup auth status` to find out, rather than assuming it isn't there (it fails with "command not found" if it isn't installed). If it's signed in to that site, use it. Check a command's exact flags with `pup <command> --help` (for example `pup metrics query --help`) before running it.
3. **Neither:** say plainly that you can't query Datadog from here, give the links in step 5, and offer to install `pup` (`brew tap datadog-labs/pack && brew install datadog-labs/pack/pup`, or `npm install -g @datadog/pup`) and run `pup auth login`, but only with the user's agreement: both change their machine, and the login opens a browser. Don't show the preview chart in this case: without a query you don't know whether data has arrived.

Never print an API or application key, and never pass one on a command line: either would leave it in the transcript or the shell history. That includes `env` or `printenv` output: to check whether a key is set, test for it without printing it (`[ -n "$DD_API_KEY" ] && echo set || echo unset`). You don't need the keys for this check: the MCP server and `pup` bring their own sign-in.

## 2. Look for data from the last 15 minutes

`<SERVICE>` is the `DD_SERVICE` you set, or the function name. `<FUNCTION>` is the function name, lowercased (Datadog lowercases the `functionname` tag).

- **Enhanced metrics** (the extension sends them, no AWS integration needed): `sum:aws.lambda.enhanced.invocations{functionname:<FUNCTION>}.as_count()` (`pup metrics query --query="..." --from=15m`).
- **Traces:** spans with `service:<SERVICE>` (`pup traces search --query="service:<SERVICE>" --from=15m`). Invocations with no spans means the extension runs but the tracer doesn't load.
- **Logs:** `service:<SERVICE>` (`pup logs search --query="service:<SERVICE>" --from=15m`).

Query once. Data usually takes 2-5 minutes to show up after the first invocation, so an empty result soon after a deploy is normal: don't loop on it.

## 3. Show it

If you couldn't query Datadog (step 1, "Neither"), skip this step: go to step 5, and with the links, offer to install `pup`.

Chart one metric over the last 15 minutes:

`avg:aws.lambda.enhanced.duration{functionname:<FUNCTION>} by {functionname}`. It comes from the extension, so it shows up whether or not the AWS integration is set up (`aws.lambda.duration` needs the integration).

**If the metric has points**, always draw the chart, even when spans or logs are missing (a sentence saying data arrived isn't the same as showing it): an ASCII line chart from the points in a box: the metric name and `<SERVICE>` as the title, the Y axis scaled to the actual min and max (the metric reports seconds: label the axis in ms), box-drawing characters for the line, about 50 columns wide. Under it, one line with what else arrived: span count and top resources (for example `GET /orders`), log lines, errors, and the latest timestamp.

**If you queried and nothing has arrived yet**, show this preview instead, labeled as a preview so it can't be mistaken for their data, and offer to check again in a few minutes:

    ┌──────────────────────────────────────────────────────────┐
    │  aws.lambda.enhanced.duration  (preview)                 │
    │                                                          │
    │  500ms ┤                                     ╭──╮        │
    │  375ms ┤                 ╭───╮            ╭──╯  ╰─       │
    │  250ms ┤           ╭─────╯   ╰──╮    ╭────╯              │
    │  125ms ┤   ╭───────╯            ╰────╯                   │
    │    0ms ┼───╯                                             │
    │        └────────────────────────────────────────────     │
    │                                                          │
    │  Metrics are on their way — check back in a few minutes  │
    └──────────────────────────────────────────────────────────┘

Then confirm what's instrumented and that data will appear shortly.

## 4. Still nothing on a second check

If the user asks again, run steps 1 and 2 again first (`pup auth status`, then the queries): data may have arrived since. If there's still none 10 minutes after they sent invocations, check, in order, and tell them what you found:

- the function was actually invoked since the deploy (its invocations in CloudWatch, or ask);
- the deployed function has the Datadog layers and the site and key settings you set: `aws lambda get-function-configuration --function-name <name> --query '{layers: Layers[].Arn, env: keys(Environment.Variables)}'` (names only, never values);
- `DD_SITE` matches the site you're querying;
- the function's CloudWatch logs for `DATADOG` / extension errors (an invalid key or an unreachable site shows up there).

## 5. Links

- Serverless view: `<app URL>/functions`, every Lambda function with its metrics, traces, and logs, including the enhanced metrics (cold starts, estimated cost, billed duration, memory)
- APM service page: `<app URL>/apm/services/<SERVICE>`, and the service map: `<app URL>/apm/map`
- Logs: `<app URL>/logs?query=service%3A<SERVICE>`
- Monitors: `<app URL>/monitors/create`, to alert on errors, latency, or cold starts
- Dashboards: `<app URL>/dashboard/lists`
