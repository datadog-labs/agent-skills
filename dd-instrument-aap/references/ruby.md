# Ruby

Open this in step 5 for a Ruby service outside AWS Lambda. The tracer is the `datadog` gem. Supported frameworks: `rails`, `sinatra`, `rack`, `grape`, `graphql`.

On Kubernetes with APM off, follow the Kubernetes section of [deployments.md](deployments.md) first. When it picks Admission Controller injection, skip the gem install and container steps here. A bare Rack app never uses injection, because its `config.ru` loads the gem, and neither does an Alpine (musl) image.

## Install the gem

When the Gemfile has no Datadog gem yet, add this line once, in the repository's Gemfile, and run `bundle install`:

```ruby
gem 'datadog', '~> 2.0', require: 'datadog/auto_instrument'
```

Do not add commands that change the Gemfile at run time, such as in a start script. Do not add other Datadog gems, such as `datadog-appsec` or a command wrapper. Do not wrap the start command with `ddtrace-run`, `datadog-run` or another wrapper, because the Gemfile `require` loads the instrumentation.

## Enable AAP

Pick the method that matches how Datadog starts today, and do not switch methods:

- **Auto-instrumentation** (the Gemfile line above, or no Datadog initializer): set the AAP variables from step 5 on the running app. Without APM, that includes `DD_APM_TRACING_ENABLED=false`.
- **Initializer** (APM on, with Datadog configured in code, such as `config/initializers/datadog.rb`): add AAP to the existing `Datadog.configure` block, with one `c.appsec.instrument` line per recorded framework:

  ```ruby
  Datadog.configure do |c|
    # existing configuration
    c.appsec.enabled = true
    c.appsec.instrument :rails
  end
  ```

  Still set `DD_APPSEC_AGENTIC_ONBOARDING=true` as an environment variable on the running app.

## Frameworks

With auto-instrumentation, frameworks other than bare Rack need nothing more. With an initializer, each recorded framework needs its `c.appsec.instrument :<framework>` line.

**Bare Rack** (a `config.ru` app without Rails or Sinatra, including Grape mounted directly in `config.ru`): nothing inserts the Datadog middlewares, and AppSec never instruments Rack by itself. In `config.ru`, before `run`, instrument Rack for tracing and AppSec (in the existing `Datadog.configure` block when there is one), then add the tracing middleware, unless `config.ru` already uses it, before the AppSec one:

```ruby
require 'datadog'

Datadog.configure do |c|
  c.tracing.instrument :rack
  c.appsec.instrument :rack
end

use Datadog::Tracing::Contrib::Rack::TraceMiddleware
use Datadog::AppSec::Contrib::Rack::RequestMiddleware
run App
```

Skip `require 'datadog'` when `config.ru` already loads the gem, such as through `Bundler.require`, and keep the existing `run` line. Rails and Sinatra need neither step.

## In a container image

The image build must install the updated gems: copy `Gemfile` before `bundle install`, and copy `Gemfile.lock` too, but only when the project has one, because `COPY` fails on a missing path. Keep the Gemfile line from above, without a duplicate, and set the AAP variables where the deployment reference says.
