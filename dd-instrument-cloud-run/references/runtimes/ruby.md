# Runtime: Ruby

Everything Ruby-specific. Use it together with the setup-type file under `../iac/`.

## Detect

`Gemfile`, a `ruby` base image, or a function `--runtime rubyXX`.

## Documented workload types

Services (sidecar and in-container), functions, jobs.

## Tracer package

Add the `datadog` gem to the `Gemfile`, unpinned as the docs show, and enable automatic instrumentation when it loads:

```ruby
gem 'datadog', require: 'datadog/auto_instrument'
```

Run `bundle install` to update `Gemfile.lock`; if you can't, record it and tell the user it's required before building. Use the `datadog` gem; not the legacy `ddtrace` gem or `datadog-lambda`.

The `require: 'datadog/auto_instrument'` option works for apps that call `Bundler.require` (Rails does). If the app doesn't (for example a plain Rack or Sinatra app that requires gems itself), use `gem 'datadog'` and add `require 'datadog/auto_instrument'` as the first `require` of the app's entry file (`config.ru`, `app.rb`). See `https://docs.datadoghq.com/tracing/trace_collection/automatic_instrumentation/dd_libraries/ruby/`.

Auto instrumentation traces Rack requests only for apps built with a Rack builder (`config.ru`, Rails, Sinatra), where it can insert its middleware. A plain Rack app that is a bare callable handed straight to a server (for example `Rackup::Handler::WEBrick.run(app, ...)` or `Rack::Handler::Puma.run(app, ...)`) produces no request spans unless you wrap it in the tracing middleware yourself, before it's passed to the server:

```ruby
app = Datadog::Tracing::Contrib::Rack::TraceMiddleware.new(app)
```

Keep the `require 'datadog/auto_instrument'` too. Don't replace the server call or restructure the app.

## Sidecar (terraform, yaml, datadog-ci, custom)

Nothing beyond the gem.

## In-Container

The `CMD` after `ENTRYPOINT ["/app/datadog-init"]` is the app's normal start command, for example:

```dockerfile
ENTRYPOINT ["/app/datadog-init"]
CMD ["rails", "server", "-b", "0.0.0.0"]
```

## Code changes required on every setup type

Only the `require` above, when the app doesn't use `Bundler.require`, and the middleware wrapper for a plain Rack app handed straight to a server.
