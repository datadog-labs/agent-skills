# Runtime: Java

Everything Java-specific. Use it together with the workload file under `../workloads/`.

## Detect

`pom.xml` / `build.gradle`, `java_version` / `java_server` in `application_stack`, `linuxFxVersion` `JAVA|…` / `TOMCAT|…`, `FUNCTIONS_WORKER_RUNTIME=java`, or a JDK/JRE base image.

## Documented workloads

App Service Linux code, Windows code (site extension, Preview), Linux containers (App Service and Container Apps), Functions.

Don't pin agent versions: the docs' URLs serve the latest. Don't add `dd-trace-api` unless the user asks for custom spans.

## App Service, Linux code

The Datadog Java agent has to ship with the deployment:

1. Include `dd-java-agent.jar` (from `https://dtdg.co/latest-java-tracer`) in what gets deployed so it lands at `/home/site/lib/dd-java-agent.jar`. With the `azure-webapp-maven-plugin`, add it as a deployment resource of type `lib`:

   ```xml
   <resource>
     <type>lib</type>
     <directory>${project.basedir}/datadog</directory>
     <includes>
       <include>dd-java-agent.jar</include>
     </includes>
   </resource>
   ```

   and record the download (`curl --create-dirs -fsSL -o datadog/dd-java-agent.jar 'https://dtdg.co/latest-java-tracer'`) as a build or CI step before the deploy, so the jar isn't committed. With another deploy method (`az webapp deploy --type lib --target-path dd-java-agent.jar`), add the equivalent step.
2. Set the app setting `JAVA_OPTS=-javaagent:/home/site/lib/dd-java-agent.jar`. (The docs show `--javaagent` with two dashes, which the JVM rejects; use `-javaagent`.) If `JAVA_OPTS` already exists, append to it (space-separated). On the Datadog CLI path with no IaC, pass it with `-e "JAVA_OPTS=-javaagent:/home/site/lib/dd-java-agent.jar"`; `-e` replaces the value, so if the app may already have `JAVA_OPTS`, ask the user for it and pass both.

## App Service, Windows

The site extension provides the agent (Java support is in Preview for extension v2.4+). Add nothing to the app.

## Containers (App Service Linux container, Container Apps)

Add the agent to the image's final stage and load it with `JAVA_TOOL_OPTIONS`:

```dockerfile
ADD --chmod=0644 'https://dtdg.co/latest-java-tracer' /dd_tracer/java/dd-java-agent.jar
ENV JAVA_TOOL_OPTIONS="-javaagent:/dd_tracer/java/dd-java-agent.jar"
```

- Without BuildKit, drop `--chmod=0644` and add `RUN chmod 0644 /dd_tracer/java/dd-java-agent.jar` before any `USER` directive. On a distroless final image, download in a builder stage and `COPY` it in.
- Use one absolute path in both lines. If `JAVA_TOOL_OPTIONS` is already set, append to it.
- In-container, the `CMD` after `ENTRYPOINT ["/app/datadog-init"]` is the normal start command (`CMD ["java", "-jar", "/app/app.jar"]`).

## Functions

Two agents ship with the function app, the compatibility layer's and the tracer:

1. Include both jars in the deployment package, by adding the downloads to the project's build, so every package it builds has them. A download step in CI only reaches the package when it runs between packaging and deploying, so use CI only if the build has no file you can edit.

   With Maven and the `azure-functions-maven-plugin`, add a `download-maven-plugin` execution in `pom.xml`, **declared after the `azure-functions-maven-plugin`**. Maven runs plugins bound to the same phase in the order they're declared, so the jars land in the folder that plugin has just staged and that gets deployed (`target/azure-functions/<function app name>`). Use the project's own property for the app name (often `${functionAppName}`):

   ```xml
   <plugin>
     <groupId>com.googlecode.maven-download-plugin</groupId>
     <artifactId>download-maven-plugin</artifactId>
     <version>1.13.0</version>
     <executions>
       <execution>
         <id>dd-serverless-compat-java-agent</id>
         <phase>package</phase>
         <goals><goal>wget</goal></goals>
         <configuration>
           <url>https://dtdg.co/latest-serverless-compat-java-agent</url>
           <outputDirectory>${project.build.directory}/azure-functions/${functionAppName}</outputDirectory>
           <outputFileName>dd-serverless-compat-java-agent.jar</outputFileName>
         </configuration>
       </execution>
       <execution>
         <id>dd-java-agent</id>
         <phase>package</phase>
         <goals><goal>wget</goal></goals>
         <configuration>
           <url>https://dtdg.co/latest-java-tracer</url>
           <outputDirectory>${project.build.directory}/azure-functions/${functionAppName}</outputDirectory>
           <outputFileName>dd-java-agent.jar</outputFileName>
         </configuration>
       </execution>
     </executions>
   </plugin>
   ```

   With Gradle, a task that runs after the Azure Functions package task and downloads both jars into its staging folder does the same. Without a build file to edit, download them in CI after the build step and before the deploy step, into the package folder:

   ```sh
   curl -fsSL -o dd-java-agent.jar 'https://dtdg.co/latest-java-tracer'
   curl -fsSL -o dd-serverless-compat-java-agent.jar 'https://dtdg.co/latest-serverless-compat-java-agent'
   ```

2. Pass both to the JVM, compatibility layer first:

   ```
   -javaagent:<path>/dd-serverless-compat-java-agent.jar -javaagent:<path>/dd-java-agent.jar
   ```

   `<path>` is where the jars end up in the deployed app (`/home/site/wwwroot` on Linux, `C:\home\site\wwwroot` on Windows, if they're packaged at the root). **The app setting that carries JVM options depends on the hosting plan**, per Microsoft's docs (`https://learn.microsoft.com/azure/azure-functions/functions-reference-java#customize-jvm`), which Datadog's docs defer to: `languageWorkers__java__arguments` on a Consumption plan (`Y1`, Windows or Linux), and `JAVA_OPTS` on a Premium (`EP*`) or Dedicated (App Service plan) one. If you can't tell the plan, or it's Flex Consumption (`FC1`, which that table doesn't cover), don't guess between the two: add the jars, and ask the user to confirm the setting name (give them both candidates and the link). If the setting already exists, append to it.

## Code changes required

None.
