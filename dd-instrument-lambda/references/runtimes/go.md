# Runtime: Go

Everything Go-specific. Use it together with the setup-type file under `../iac/`.

## Detect

The function runtime is `provided.al2` or `provided.al2023` with a Go binary (`go.mod`, a `bootstrap` build target, or `runtime: "go"` in SST).

## Documented setup types

Datadog CLI, Serverless Framework, AWS SAM, AWS CDK, Terraform, SST v3, Custom.

## Library layer

None. Go functions get only the extension layer, so leave out every library layer version parameter (SAM, CDK, Terraform, datadog-ci `-v`).

## Handler (Custom setup type)

Leave it unchanged.

## Code changes required on every setup type

The Go instrumentation docs require these for every setup type.

### 1. Add the library

From the function's Go module directory:

```sh
go get github.com/DataDog/dd-trace-go/contrib/aws/datadog-lambda-go/v2
```

This updates `go.mod` and `go.sum`, which the build reads, so the dependency is persisted.

### 2. Wrap the handler

```go
import (
	ddlambda "github.com/DataDog/dd-trace-go/contrib/aws/datadog-lambda-go/v2"
	"github.com/aws/aws-lambda-go/lambda"
)

func main() {
	lambda.Start(ddlambda.WrapFunction(myHandler, nil))
}
```

- Wrap the handler already passed to `lambda.Start`, without changing the handler itself.
- Keep `ddlambda`, the import name the docs use.
- If the file already calls `ddlambda.WrapFunction` or `ddlambda.WrapHandler`, don't wrap it again.

### 3. Validate

Run `go build ./...` (or the project's build target) for each module you changed.
