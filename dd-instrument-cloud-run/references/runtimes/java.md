# Runtime: Java

Everything Java-specific. Use it together with the setup-type file under `../iac/`.

## Detect

`pom.xml` / `build.gradle`, a JDK or JRE base image, or a function `--runtime javaXX`.

## Documented workload types

Services (sidecar and in-container), functions, jobs.

## Tracer (services and jobs, any setup type with a Dockerfile)

Check how the project builds its image before adding the agent. With BuildKit, add the Datadog Java agent to the final stage of the Dockerfile and load it with `JAVA_TOOL_OPTIONS`. **If the deploy configuration already sets `JAVA_TOOL_OPTIONS` on the app container** (a Terraform container `env` entry, the manifest's app container `env`, or `--set-env-vars` / `--update-env-vars`), add the `-javaagent` flag to that value instead and leave the Dockerfile's `JAVA_TOOL_OPTIONS` unchanged; only the agent download goes in the Dockerfile:

```dockerfile
ADD --chmod=0644 'https://dtdg.co/latest-java-tracer' /app/dd-java-agent.jar
ENV JAVA_TOOL_OPTIONS="-javaagent:/app/dd-java-agent.jar"
```

On a legacy builder without BuildKit, omit `--chmod=0644` and add `RUN chmod 0644 /app/dd-java-agent.jar` after the `ADD`, while the stage still runs as root and before any existing `USER` directive. If the final image cannot execute `RUN chmod` (for example, a distroless image), download and chmod the JAR in a builder stage, then copy it into the final stage at the same path.

- The docs' example uses the relative path `agent.jar`; use one absolute path in both lines so it resolves whatever the working directory is at runtime.
- If `JAVA_TOOL_OPTIONS` is already set, append `-javaagent:/app/dd-java-agent.jar` to it (space-separated) instead of replacing it.
- Append it where `JAVA_TOOL_OPTIONS` takes effect at runtime. A value set on the app container by the deploy configuration (the manifest's app container `env`, the Terraform container `env`, or `--set-env-vars` / `--update-env-vars` on the deploy command) overrides the image's `ENV`. If the deploy configuration already sets `JAVA_TOOL_OPTIONS`, append the flag there, keeping its existing options, and leave the Dockerfile's `JAVA_TOOL_OPTIONS` unchanged (never set the flag in both places); the `ADD` of the agent JAR still goes in the Dockerfile. A flag added only to the Dockerfile never reaches the running container. On a `gcloud` command line the flag value then contains a space, so quote the whole flag value, for example `--set-env-vars "DATASET=inventory,JAVA_TOOL_OPTIONS=-Xmx512m -javaagent:/app/dd-java-agent.jar"`; unquoted, the shell splits it and `gcloud` rejects the command or truncates the variable. If any value contains a comma, use gcloud's alternate delimiter: `"^@^A=x,y@B=z"`.
- Don't pin a tracer version; the URL serves the latest.
- The `dd-trace-api` dependency is only needed for `@Trace` annotations in code. Don't add it unless the user asks for custom spans.

If the project has no Dockerfile (a source deploy), use the Functions approach below.

## Functions

The Java agent has to be deployed with the function source:

1. Download the agent into the function's source directory before every deploy: `wget -O dd-java-agent.jar 'https://dtdg.co/latest-java-tracer'`. **When a CI workflow deploys the function, add this as a step in that workflow, before the deploy step and in the directory the deploy uploads**, so every deploy includes the JAR; a download you only describe to the user is missing from the next pipeline run. Only when nothing automated deploys the function, record the command and tell the user to run it before deploying. Either way, the JAR must not be ignored by `.gcloudignore`.
2. Set `JAVA_TOOL_OPTIONS=-javaagent:/workspace/dd-java-agent.jar` on the function (the buildpacks app directory is `/workspace`), where the setup-type file sets environment variables.

## In-Container

The `CMD` after `ENTRYPOINT ["/app/datadog-init"]` is the app's normal start command, for example:

```dockerfile
ENTRYPOINT ["/app/datadog-init"]
CMD ["java", "-jar", "/app/app.jar"]
```

## Code changes required on every setup type

None.
