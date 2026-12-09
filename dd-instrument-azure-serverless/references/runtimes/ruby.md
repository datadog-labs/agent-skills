# Runtime: Ruby

Everything Ruby-specific. Use it together with the workload file under `../workloads/`.

## Detect

`Gemfile`, or a `ruby` base image.

## Documented workloads

Linux containers only (App Service Linux container, Container Apps; sidecar or in-container). Ruby isn't documented for App Service code apps or Functions: stop for those and tell the user.

## Tracer package

Add the `datadog` gem to the `Gemfile`, unpinned as the docs show, with automatic instrumentation:

```ruby
gem 'datadog', require: 'datadog/auto_instrument'
```

Run `bundle install` to update `Gemfile.lock`, or record it. Use `datadog`, not the legacy `ddtrace` gem.

`require: 'datadog/auto_instrument'` works for apps that call `Bundler.require` (Rails does). Otherwise (a plain Rack or Sinatra app), use `gem 'datadog'` and add `require 'datadog/auto_instrument'` as the first `require` of the entry file (`config.ru`, `app.rb`).

## In-container

The `CMD` after `ENTRYPOINT ["/app/datadog-init"]` is the normal start command (`CMD ["rails", "server", "-b", "0.0.0.0"]`).

## Code changes required

Only the `require` above, when the app doesn't use `Bundler.require`.
