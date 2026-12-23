---
name: dd-git-tagging
description: Tag one service's traces with its Git commit and repository URL, the telemetry half of Datadog source code integration, following Datadog's docs, then confirm tagged traces arrive. Use when code links or inline source don't show up, a service shows as untagged, or another skill needs Git metadata. Not for connecting GitHub (use dd-github-onboarding).
metadata:
  version: "0.6.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,source-code-integration,git,apm,tagging
  alwaysApply: "false"
---

# Datadog Git metadata tagging

[Source code integration](https://docs.datadoghq.com/source_code/) has two halves: connecting the Git provider to Datadog, and tagging telemetry with the commit and repository it came from. This skill does the second half for one service. A service counts as tagged when its spans carry both `git.commit.sha` and `git.repository_url`.

**Inputs:** the service name and, optionally, the env. Use them if the caller passed them. Otherwise read `DD_SERVICE` and `DD_ENV` from the project's config; with several services and no name given, ask which one.

## Rules

- Change only how the two Git values reach the service, plus `DD_VERSION` if step 2 calls for it. No unrelated edits, and no notes or docs files: explanations go in the report.
- Compute both values when the service builds or launches, never as literals: a committed SHA is wrong after the next commit.
- Strip credentials from the repository URL so a `user:token@` never lands in an image or in telemetry (step 3).
- Done means the check below passes. If you can't run or deploy the service, report the changes and how to confirm them.
- Run the check script as its own command, even if other commands were refused.

## 1. Check

```bash
python3 -I -B <this-skill-dir>/scripts/check_git_tags.py --service <service> [--env <env>] --json
```

It authenticates with the signed-in `pup` session, or with `DD_API_KEY`, `DD_APP_KEY`, and `DD_SITE` when pup isn't signed in. Without either, run the same search with the Datadog MCP `aggregate_spans` tool (count, last 15 minutes; widen the window only if that finds nothing, since older spans are searchable only when indexed), using the `query` the script would print:

```
@_top_level:1 service:<service> [env:<env>] (git.commit.sha:* OR @git.commit.sha:* OR @_dd.git.commit.sha:*) (git.repository_url:* OR @git.repository_url:* OR @_dd.git.repository_url:*)
```

A non-zero count means tagged. On zero:

1. Search again without the two Git clauses, to tell **untagged** from **no spans**.
2. If that finds nothing too, drop `@_top_level:1` and run both searches again: spans sent without an Agent may not carry it.

| Exit | Status | Do |
|---|---|---|
| 0 | `tagged` | Nothing to change. Report the commit and repository it found, and stop. If `source` is `tracer`, the spans carry both values but Datadog hasn't turned them into `git.*` tags: report that as a Datadog-side gap rather than adding `DD_TAGS`. |
| 2 | `untagged` | Spans arrive without one or both values (`has_commit_sha`, `has_repository_url`). If both are true, different spans carry each value, which usually means two processes or tracers. Go to step 2. |
| 3 | `no_spans` | Nothing from this service in the searched window (by default 15 minutes, then a day of indexed spans). If the service isn't instrumented or running yet (for example, another skill is setting it up), go to step 2 and check again once it runs. Otherwise confirm the service name and env with the user before editing. |
| 1 | error | Report the message. A 403 means the key or session can't read APM data. |

## 2. Inspect

Find every place the service is built and started: Dockerfile `ARG`/`ENV`/`CMD`, compose, Kubernetes or Helm manifests, platform config (Procfile, `app.yaml`, `fly.toml`, `render.yaml`), CI workflows that build images or deploy, and launch scripts (`package.json` `scripts.start`, a gunicorn or uvicorn command). Look for existing `DD_GIT_COMMIT_SHA` and `DD_GIT_REPOSITORY_URL`. If they exist but the check says untagged, they usually don't reach the process because of one of these:

- A Dockerfile `ARG` with no matching `ENV` in the final stage, so the value exists at build time only. Multi-stage builds need both in the runtime stage.
- `.git` is in `.dockerignore`, so a `git` call inside the image returns nothing. Pass the values as build args instead.
- CI sets them in the build job, but the deploy doesn't pass them to the container.
- A hardcoded SHA or a placeholder like `<repo-url>`.

Check whether `DD_VERSION` can repeat across different deployed commits, for example if it comes from a package version that isn't bumped between builds. If so, set both `DD_VERSION` and `DD_GIT_COMMIT_SHA` from the same full commit SHA at build or launch, and say so in the report. If `DD_VERSION` is unset, leave it unless the calling skill asks for it.

If the deploy path already computes both values on each build or launch, and none of the causes above apply, change nothing, even if another launch path such as a local start script doesn't set them. The running service was built some other way or before this config existed. Skip to step 5 and tell the user to redeploy through that path.

## 3. Configure

Fetch https://docs.datadoghq.com/source_code/service-mapping/ and follow the page for the service's language (or **Other Languages**) and the way it's built: `DD_GIT_COMMIT_SHA` and `DD_GIT_REPOSITORY_URL` in the running process, a bundler plugin, Docker build args, or image labels. The docs leave out:

- **Credentials in the remote URL.** `git config --get remote.origin.url` can return `https://user:token@host/...`. Strip them: `git config --get remote.origin.url | sed -E 's#://[^/@]*@#://#'`.
- **CI builds.** A CI checkout can be shallow or detached, so use the provider's variables instead of `git`: GitHub Actions `${{ github.sha }}` and `${{ github.server_url }}/${{ github.repository }}`; GitLab CI `$CI_COMMIT_SHA` and `$CI_PROJECT_URL`; CircleCI `$CIRCLE_SHA1` and `$CIRCLE_REPOSITORY_URL`. Update every step that builds or deploys, not only one.
- **Platforms that inject the commit.** Map their variable, such as Vercel `VERCEL_GIT_COMMIT_SHA` or Render `RENDER_GIT_COMMIT`; set the repository URL as a plain config value, since it doesn't change.
- **No build or deploy config.** Compute both in the launch command:
  ```bash
  sha="$(git rev-parse HEAD)" url="$(git config --get remote.origin.url | sed -E 's#://[^/@]*@#://#')"; DD_GIT_COMMIT_SHA="$sha" DD_GIT_REPOSITORY_URL="$url" <existing start command>
  ```

No code change is needed. Don't add Git keys to `DD_TAGS`: the two `DD_GIT_*` variables are enough, with or without an Agent. If you can't run `git` in your session, wire the computation anyway: it runs when the service builds or launches.

## 4. Confirm

Restart the service with the new config (or rebuild the image), send it a few requests, and wait for tagged spans:

```bash
python3 -I -B <this-skill-dir>/scripts/check_git_tags.py --service <service> [--env <env>] --from now-15m --wait 300 --json
```

If the service only runs through a deploy you can't trigger, skip this and tell the user the change applies from the next deploy, with the check command to run afterward.

## 5. Report

1. One line first: `Tagged: <service> (env <env>) spans carry commit <sha> from <repository_url>.`, or `Already tagged: …`, or `Not verified: <reason>. <What to do>.`
2. Each changed file, with why it's needed, including any `DD_VERSION` you replaced.
3. If the remote URL held credentials, tell the user the token is still stored in `.git/config`.
4. If the Git provider isn't connected to Datadog yet, say that code links also need that half, and suggest `dd-github-onboarding` for GitHub.
