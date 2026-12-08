# Resolving the latest Datadog layer versions

Use this whenever a setup-type file says to set a layer version, or when you find an existing pinned version during an audit. Never guess or reuse a version number from memory; they change often.

Look up the latest GitHub release tag for the layer's repo:

```sh
curl -fsSI https://github.com/DataDog/<repoName>/releases/latest | grep -io '/tag/[^[:space:]]*' | cut -d/ -f3 | grep .
```

| Layer | `<repoName>` | Tag → layer version |
|---|---|---|
| Extension (every runtime) | `datadog-lambda-extension` | strip the leading `v` (`v101` → `101`) |
| Library (per runtime) | from the runtime file's "Library layer" table under `../runtimes/` | as the runtime file says |

Empty output (exit status 1) means the lookup failed. Do **not** guess a version. Retry once. If it still fails:
- Serverless Framework, Terraform, Datadog CLI: leave the version out, since these default to the latest.
- AWS SAM, AWS CDK, SST v3, Custom: these need an explicit version, so stop and ask the user for it.
