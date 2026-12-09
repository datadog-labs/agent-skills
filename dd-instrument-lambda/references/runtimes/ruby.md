# Runtime: Ruby

Everything Ruby-specific. Use it together with the setup-type file under `../iac/`.

## Detect

The function runtime is `ruby3.x` (for example `ruby3.3`).

## Documented setup types

Datadog CLI, Serverless Framework, AWS SAM, AWS CDK, Terraform, Custom. **Not SST v3.** On Terraform, Ruby needs a 4.x release of the `lambda-datadog` module (AWS provider >= 6); module `3.2.2` (AWS provider 5.x) has no Ruby layer. See `../iac/terraform.md`. Ruby functions in an SST app are handled as an undocumented tool (SKILL.md Phase 1a).

## Library layer

| | Value |
|---|---|
| Layer name (x86_64) | `Datadog-Ruby3-<N>` — `ruby3.3` → `Datadog-Ruby3-3` |
| Layer name (arm64) | `Datadog-Ruby3-<N>-ARM` |
| Latest version | repo `datadog-lambda-rb`; the layer version is the tag's **minor** component (`v3.30.0` → `30`). See `../common/layer-versions.md`. |

## Layer version parameter by setup type

| Setup type | Parameter |
|---|---|
| AWS SAM | `rubyLayerVersion` |
| AWS CDK | `rubyLayerVersion` (TypeScript), `ruby_layer_version` (Python), `RubyLayerVersion` (Go) |
| Terraform | `datadog_ruby_layer_version` |
| Datadog CLI | `-v` |

## Handler (Custom setup type)

Leave it unchanged. The wrapper below does the work.

## Code changes required on every setup type

Wrap each instrumented handler. The `datadog/lambda` library comes from the Ruby layer; don't add a gem for it.

```ruby
require 'datadog/lambda'

Datadog::Lambda.configure_apm do |c|
  # Enable the instrumentation
end

def handler(event:, context:)
  Datadog::Lambda.wrap(event, context) do
    # existing handler body, unchanged
  end
end
```

- Put `require 'datadog/lambda'` and the `configure_apm` block at the top of the handler file, once per file.
- Wrap the existing body of each handler method in `Datadog::Lambda.wrap(event, context) do ... end`, preserving its return value. If the handler uses different argument names, pass those instead.
- If the file already calls `Datadog::Lambda.wrap`, don't wrap it again.
