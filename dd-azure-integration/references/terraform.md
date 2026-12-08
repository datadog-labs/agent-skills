# Azure integration Terraform template

The standalone configuration lives in **`references/terraform.tf.template`** (same directory as this
file). It defines the app registration and its rotating client secret, the service principal, the
Monitoring Reader assignments for subscriptions and management groups, the full Microsoft Graph
permission set, the optional Security Reader assignments (CSPM), and the `datadog_integration_azure`
registration.

## Contents

- **Filling it in** — the placeholder table, and the deterministic (`azure.py generate`) vs by-hand paths
- **Variants** — subscriptions only, management groups only, CSPM, host filters, extending an existing
  project, remote backend
- **Automated log forwarding (LFO)** — what `--enable-log-forwarding` writes (`datadog-lfo.tf`, the
  pinned ARM template), and the by-hand substitution table
- **Secretless auth** — the recommended flow: the federated identity credential, where its
  issuer and subject come from, and when the client-secret variant still applies

## Filling it in

**Deterministic path (preferred):** `scripts/azure.py generate` substitutes the placeholders and
applies the right variant. See the SKILL.md "Generate" phase for the exact invocation.

**By hand** (no-shell environments, or a variant the script does not cover): read the template and
substitute every placeholder yourself:

| Placeholder | Source |
|---|---|
| `<TENANT_ID>` | Phase 1 - the Entra tenant ID. Both providers are pinned to it so a guest/multi-tenant login cannot create the app in a different tenant than the one you checked for duplicates |
| `<SUBSCRIPTION_IDS>` | Phase 1 - a **complete HCL list** of the subscriptions to monitor directly, e.g. `["sub-a", "sub-b"]`, or `[]` when scope is management groups only. Never a bare comma-separated fragment: the placeholder replaces the whole expression, brackets included |
| `<MANAGEMENT_GROUP_NAMES>` | Phase 1 - a complete HCL list, e.g. `["mg-root"]`, or `[]` when none |
| `<PROVIDER_SUBSCRIPTION_ID>` | Provider authentication only (the `azurerm` provider needs one subscription ID); it gets **no** role assignment. Default: the first monitored subscription; for management-group-only scope use one from inside the groups |
| `<DD_SITE>` | the confirmed site (`DD_SITE`, from setup's keys step) |
| `<CSPM_ENABLED>` | `true` only when CSPM is wanted; `false` otherwise |
| `<HOST_FILTERS>` | comma-separated tag list (e.g. `env:prod,team:core`), empty when monitoring everything. Escape `\` and `"` when substituting by hand |
| `<FED_ISSUER>` / `<FED_SUBJECT>` | secretless auth only: the OIDC issuer and subject from the Azure integration tile's Terraform + Secretless Auth dialog - per-org values, never guessed. The audience is fixed: `api://AzureADTokenExchange` |

## Variants

- **Subscriptions only (no management groups).** Set `management_group_names = []` and delete the
  `azurerm_role_assignment.monitoring_reader_management_group` resource **and** its entry in the
  `datadog_integration_azure` `depends_on` list. `generate` does both when no management groups are
  given.
- **Management groups only.** Set `azure_subscription_ids = []` and delete the
  `azurerm_role_assignment.monitoring_reader_subscription` resource and its `depends_on` entry; set
  `provider_subscription_id` to a subscription from inside one of the groups (the `azurerm` provider
  requires one even when every role assignment is at group scope). Datadog discovers the group's
  subscriptions itself.
- **Cloud Security posture (CSPM).** Set `cspm_enabled = true` and keep the two
  `security_reader_*` role assignments (`Security Reader` in addition to `Monitoring Reader`).
  Without CSPM, delete both Security Reader blocks - `generate --cspm` keeps them, otherwise they
  are dropped.
- **Host filters.** `host_filters` restricts which VMs are monitored; leave `""` to monitor everything.
- **Secretless auth (the recommended flow).** `--secretless --fed-issuer <ISSUER> --fed-subject <SUBJECT>`: the `azuread_application_federated_identity_credential` replaces the client secret, the password and `time_rotating` resources are dropped, and `secretless_auth_enabled = true` replaces `client_secret`. Not supported on the government sites or Azure sovereign clouds; there the client-secret variant applies.
- **Extending an existing project.** Add the `locals` block (the resources reference it) and the
  resources below the `provider` blocks to the existing project, plus any `required_providers`
  entries it is missing - do not regenerate providers, variables, or terraform blocks that already
  exist. `generate --resources-only` emits exactly that form; put it in a new file such as
  `datadog-azure-integration.tf`. Check the existing providers pin the same tenant and site first
  (see SKILL.md Phase 2).
- **Remote backend.** The template carries no backend block by default (local state); the
  `generate --backend-*` flags embed the `backend "azurerm"` block (see SKILL.md Phase 1 for the
  gate and Phase 2 for the provisioning). Substituting by hand: add the
  same block inside `terraform {}` - `resource_group_name`, `storage_account_name`,
  `container_name`, `key`, `use_azuread_auth = true`, and the tenant/subscription
  pinned - never a storage access key. Add it only once the backend decision is settled; while
  it is open, keep the block commented out or absent and ask first - placeholder values such as
  `<BACKEND_RESOURCE_GROUP>` leave the written config unusable and bake the unresolved decision
  into `main.tf`.

## Automated log forwarding (LFO) - optional, same onboarding

With `--enable-log-forwarding`, `generate` writes two extra files next to the integration
configuration (and refuses the flag on sites the product does not support):

- **`datadog-lfo.tf`** - rendered from `references/lfo.tf.template`: a sensitive
  `lfo_datadog_api_key` variable, the `lfo_*` locals, and a single
  `azurerm_management_group_template_deployment` ordered after the integration registration.
  It reuses the project's existing `azurerm` provider - no terraform/provider blocks of its own,
  so it composes with the standalone configuration and with `--resources-only` alike. The locals
  are `lfo_`-prefixed to never collide with the integration's.
- **`lfo-azuredeploy.json`** - Datadog's own ARM template, fetched at the pinned upstream commit
  (`azure-logging_install-v0.1.19`, `bb854e5`) and SHA-256-verified before it is written; a
  mismatch or download failure is a hard stop. The wrapper deliberately does **not** reimplement
  the control plane as Terraform resources: Datadog's template is the product, and a wrapper
  cannot drift while a copy would.

Substituting by hand (no-shell environments): fill the placeholders from Phase 1 the same way -
`<LFO_MANAGEMENT_GROUP_ID>` becomes
`/providers/Microsoft.Management/managementGroups/<name>` (root group name = tenant ID),
`<LFO_LOCATION>` the control-plane region, `<LFO_CONTROL_PLANE_SUBSCRIPTION_ID>` /
`<LFO_RESOURCE_GROUP>` the control plane's home, `<LFO_MONITORED_SUBSCRIPTIONS>` a complete HCL
list of subscriptions to forward from, `<LFO_TAG_FILTERS>` the tag filter string, and
`<LFO_PII_RULES_LINES>` a complete HCL list with **one YAML line of the scrubber rules per
string** (the param joins them with newlines). The API key is deliberately NOT a placeholder: it
arrives as the variable's value via `TF_VAR_lfo_datadog_api_key` at plan/apply time.
`<LFO_TAG_FILTERS>` and `<LFO_PII_RULES_LINES>` are normally **empty** - requirements gathering
asks no filtering question; everything in every forward-from subscription is forwarded,
unfiltered and unredacted, unless the user asked for filters or scrubber rules.

Two semantics that differ from the installer script path (the dd-azure-log-forwarding skill):
updates here are redeployments - the ARM template extends an existing forwarder's scope, and
because the parameters are Terraform locals, every change shows in the plan instead of the
installer's omit-means-wipe behavior on tag filters. Teardown, however, is not
`terraform destroy`: destroying the deployment resource removes the record, not the created
control plane - use the uninstall script.

## Secretless auth - the recommended flow

Azure's equivalent of the keyless models AWS and GCP use (role assumption and service-account
impersonation): an `azuread_application_federated_identity_credential` on the app registration
trusts Datadog's OIDC identity, and `datadog_integration_azure` registers with
`secretless_auth_enabled = true` and no client secret at all - no secret is minted, so nothing
secret reaches state and the 1-year rotation problem disappears.
`generate --secretless --fed-issuer <ISSUER> --fed-subject <SUBJECT>` renders exactly this
variant: the federated credential replaces `azuread_application_password` and `time_rotating`, the
credential joins the integration's `depends_on`, and `client_secret` is replaced by
`secretless_auth_enabled = true`.

The **issuer** and **subject** are per-org values - copy both from the Azure integration tile's
**+ Add New App registration → Terraform → Secretless Auth** dialog (an existing app registration:
its **General** tab → **Set Up Secretless Auth**), and never guess or hardcode them; the audience is
fixed, `api://AzureADTokenExchange`. Requires the `azuread` provider (>= 3.7.0). Not supported on
the government sites (`ddog-gov.com`, `us2.ddog-gov.com`) or Azure sovereign clouds - there, and
for an existing registration still rotating a secret, the client-secret variant of this template
applies unchanged.

An existing integration can also migrate in place from the tile (**Set Up Secretless Auth**, via
Azure CLI / Terraform / Azure Portal; on success Datadog removes the client secret server-side) -
but for a Terraform-managed registration prefer the variant switch: re-render with `--secretless`,
and the plan shows the password and rotation resources being destroyed.

Substituting by hand (no-shell environments): fill `<FED_ISSUER>` and `<FED_SUBJECT>` from the same
dialog, keep the `api://AzureADTokenExchange` audience literal, and drop the
`azuread_application_password` and `time_rotating` blocks and the `client_secret` line. Sources:
[Getting Started with Azure](https://docs.datadoghq.com/getting_started/integrations/azure/) and
the [secretless announcement](https://www.datadoghq.com/blog/azure-secretless-authentication/).
