# Setup type: YAML Deploy — sidecar in the service manifest

Manifest-specific steps only. For the tracer and code changes, use the runtime file under `../runtimes/` (the "Sidecar" section).

Use this when a Knative service manifest (`apiVersion: serving.knative.dev/v1`, `kind: Service`) is what gets deployed: `gcloud run services replace <file>`, or Cloud Deploy / Skaffold rendering it. You add the `serverless-init` sidecar, a shared in-memory volume for logs, and the Datadog environment variables to the manifest.

## 1. Labels

Under the service's `metadata.labels`, merging with what's there:

```yaml
metadata:
  labels:
    service: '<SERVICE_NAME>'
    dd_sls_skill: 'true'
```

Also add `service: '<SERVICE_NAME>'` under `spec.template.metadata.labels`, as the docs do. `<SERVICE_NAME>` is the `DD_SERVICE` value: an existing `DD_SERVICE` if the project has one, otherwise the Cloud Run service name (`metadata.name`). It must be a valid label value (lowercase letters, digits, `_`, `-`, at most 63 characters); if it isn't, ask the user for one (SKILL.md ground rules).

## 2. The app container

In the existing app container, merging into what's there. A single-container manifest may leave out `ports` (Cloud Run then uses 8080), but once a sidecar is added, Cloud Run needs exactly one container to declare the ingress port, or it rejects the revision. If **no** container declares `ports`, add `- containerPort: 8080` (or the port the app listens on) to the app container, and give it a `name` if it has none. If another container already declares it (for example an ingress proxy in front of the app), leave that as the ingress and don't add a second one.

```yaml
        - name: <existing>
          image: <existing>
          ports:
            - containerPort: 8080       # unchanged
          env:
            - name: DD_SERVICE
              value: '<SERVICE_NAME>'
            # plus the runtime file's variables, e.g. NODE_OPTIONS
          volumeMounts:
            - mountPath: /shared-volume
              name: shared-volume
```

Remove `DD_AGENT_HOST` / `DD_TRACE_AGENT_URL` if present. Don't put `DD_API_KEY` or `DD_SITE` on the app container; they belong on the sidecar.

## 3. The sidecar container

Append to `spec.template.spec.containers`:

```yaml
        - name: datadog-sidecar
          image: gcr.io/datadoghq/serverless-init:1
          env:
            - name: DD_SITE
              value: '<DATADOG_SITE>'
            - name: DD_API_KEY
              valueFrom:
                secretKeyRef:
                  name: datadog-api-key
                  key: latest
            - name: DD_SERVICE
              value: '<SERVICE_NAME>'
            - name: DD_SERVERLESS_LOG_PATH
              value: /shared-volume/logs/*.log
            - name: DD_HEALTH_PORT
              value: '5555'
          resources:
            limits:
              cpu: 1000m
              memory: 512Mi
          startupProbe:
            failureThreshold: 3
            periodSeconds: 10
            tcpSocket:
              port: 5555
            timeoutSeconds: 1
          volumeMounts:
            - mountPath: /shared-volume
              name: shared-volume
```

- The sidecar has **no** `ports`; only the app container receives traffic.
- `DD_API_KEY` — from `../common/credentials.md`. Use a `secretKeyRef` to the project's existing Secret Manager secret if it has one; otherwise to `datadog-api-key`, and tell the user to create it. Never a literal `value`. The runtime service account (`spec.template.spec.serviceAccountName`, or the default compute service account) needs `roles/secretmanager.secretAccessor` on the secret.
- `DD_HEALTH_PORT` and the probe port must match, and must not be the app's port.
- The image tag is `1`; see `../common/versions.md`.
- `DD_SERVERLESS_LOG_PATH` starts with a `/`. (The docs' example omits it; the CLI and Terraform module defaults have it.)
- Don't copy the docs example's optional variables (`DD_ENV`, `DD_VERSION`, `DD_SOURCE`, `DD_LOGS_INJECTION`, and especially `DD_LOG_LEVEL: debug`) unless the project already sets them or the user asks.

## 4. The shared volume

Under `spec.template.spec.volumes`, merging with existing volumes:

```yaml
      volumes:
        - name: shared-volume
          emptyDir:
            medium: Memory
            sizeLimit: 512Mi
```

The app must write log files under `/shared-volume/logs/` for the sidecar to ship them. Tell the user that, and don't change the app's logging unless they ask.

## 5. Validate

Parse the manifest to check it's valid YAML (see `../common/verify-report.md`) and re-read it to confirm both containers mount the volume. Do not run `gcloud run services replace`.
