#!/usr/bin/env python3
"""logs.py — Google-side checks for Datadog GCP log forwarding inside dd-gcp-integration.

Subcommands
-----------
  network-check   Read-only verdict on where Dataflow workers can run: the subnets in
                  the host project's region (picking the `default` network's subnet
                  explicitly), the effective compute.vmExternalIpAccess org policy, and -
                  when external IPs are forbidden - Private Google Access and NAT
                  coverage on the subnet. Prints JSON.
  check-overlap   Reject overlapping log-forwarding scopes: a project inside a selected
                  folder (or a folder inside another selected folder) would be exported
                  twice - duplicate logs and double ingestion cost. Prints JSON.

Credential resolution, HTTP and error handling are discover.py's (this script reuses them
via importlib so there is one token ladder, not two); the bearer token only ever goes into
in-process request headers. Run as:

    python3 -I -B <skill>/scripts/logs.py <subcommand> [options]
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import pathlib
import sys

_SCRIPTS = pathlib.Path(__file__).resolve().parent


def _load_discover():
    spec = importlib.util.spec_from_file_location("discover", _SCRIPTS / "discover.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class LogsError(Exception):
    pass


def _die(msg: str, code: int = 1) -> None:
    print(f"✗ {msg}", file=sys.stderr)
    sys.exit(code)


def _parse_ids(value: str) -> list[str]:
    return [part.strip() for part in (value or "").split(",") if part.strip()]


# ---------------------------------------------------------------- network-check

COMPUTE = "https://compute.googleapis.com/compute/v1"
CRM_V1 = "https://cloudresourcemanager.googleapis.com/v1"
CRM_V2 = "https://cloudresourcemanager.googleapis.com/v2"


def _list_subnets(call, project: str, region: str) -> list[dict]:
    page = call(f"{COMPUTE}/projects/{project}/regions/{region}/subnetworks")
    return [
        {
            "name": item.get("name", ""),
            "network": str(item.get("network", "")).rsplit("/", 1)[-1],
            "private_ip_google_access": bool(item.get("privateIpGoogleAccess")),
        }
        for item in page.get("items", []) if isinstance(item, dict)
    ]


def _effective_ip_policy(call, project: str) -> str:
    """'allowed', 'forbidden', or 'unknown' - never guessed. Any listPolicy beyond
    allValues=ALLOW restricts some set of VMs, and workers are not knowable up front, so a
    restrictive list counts as forbidden; a failed lookup counts as unknown (the SKILL's
    rule: treat don't-know as forbidden)."""
    try:
        policy = call(
            f"{CRM_V1}/projects/{project}:getEffectiveOrgPolicy",
            method="POST",
            payload={"constraint": "constraints/compute.vmExternalIpAccess"},
        )
    except Exception as error:  # noqa: BLE001 - any failure means "cannot determine"
        print(f"  org-policy lookup failed ({str(error)[:200]})", file=sys.stderr)
        return "unknown"
    list_policy = policy.get("listPolicy")
    if not isinstance(list_policy, dict):
        return "allowed"
    if list_policy.get("allValues") == "DENY":
        return "forbidden"
    if list_policy.get("allValues") == "ALLOW" and not list_policy.get("allowedValues"):
        return "allowed"
    return "forbidden"


def _no_default_subnet_verdict(subnets: list) -> str:
    """Without a `default`-network subnet, the verdict depends on whether the region has any
    subnet at all: some subnets means the workers can use one of them (ask which); none means
    Dataflow has nothing to attach to - a stop, never a network created by this skill."""
    return "no_default_network" if subnets else "no_subnets"


def _chosen_subnet_name(chosen: str, region: str) -> tuple[str | None, str | None]:
    """Resolve a non-URL --subnetwork value to the subnet name to look for: a bare name, or
    the regional path this script itself prints for generate (regions/<R>/subnetworks/<NAME>).
    Returns (name, mismatch_note) - the note is set when the path names a region other than
    the one being checked, which no name match can rescue: generate embeds the value verbatim
    and the Dataflow workers run in the pipeline's region."""
    if not chosen:
        return None, None
    if not chosen.startswith("regions/"):
        return chosen, None
    parts = chosen.split("/")
    if len(parts) != 4 or parts[2] != "subnetworks" or not parts[3]:
        return None, None
    if parts[1] != region:
        return None, (
            "subnet path %r names region %s but the check ran for %s - the workers run in the "
            "pipeline's region, so pick a subnet in %s (or re-run against %s)"
            % (chosen, parts[1], region, region, parts[1])
        )
    return parts[3], None


def _nat_covers_subnet(call, project: str, region: str, network: str, subnet: str) -> str:
    """'yes', 'no', or 'unknown': a router NAT on the subnet's network covers the workers
    when it nats ALL_SUBNETWORKS_* ranges, or names this subnet with ALL/PRIMARY ranges."""
    try:
        page = call(f"{COMPUTE}/projects/{project}/regions/{region}/routers")
    except Exception as error:  # noqa: BLE001
        print(f"  router lookup failed ({str(error)[:200]})", file=sys.stderr)
        return "unknown"
    routers = [r for r in page.get("items", []) if isinstance(r, dict)
               and str(r.get("network", "")).rsplit("/", 1)[-1] == network]
    nats = [nat for router in routers for nat in router.get("nats", []) or [] if isinstance(nat, dict)]
    if not nats:
        return "no"
    for nat in nats:
        ranges = nat.get("sourceSubnetworkIpRangesToNat", "")
        if ranges in ("ALL_SUBNETWORKS_ALL_IP_RANGES", "ALL_SUBNETWORKS_ALL_PRIMARY_IP_RANGES"):
            return "yes"
        for entry in nat.get("subnetworks", []) or []:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name", "")).rsplit("/", 1)[-1]
            if name == subnet and entry.get("sourceIpRangesToNat") in (
                ["ALL_IP_RANGES"], ["PRIMARY_IP_RANGE"],
            ):
                return "yes"
    return "no"


def cmd_network_check(args: argparse.Namespace) -> int:
    discover = _load_discover()
    discover._TOKEN = discover.resolve_token()
    call = discover._http_json

    project, region = args.project, args.region
    subnets = _list_subnets(call, project, region)
    default_subnets = [s for s in subnets if s["network"] == "default"]
    default = default_subnets[0] if default_subnets else None

    chosen = getattr(args, "subnetwork", "") or ""
    chosen_url = chosen.startswith("http")
    chosen_name, region_note = (None, None) if chosen_url else _chosen_subnet_name(chosen, region)
    selected = None
    if chosen_url:
        selected = {"name": chosen.rsplit("/", 1)[-1], "network": "", "private_ip_google_access": None,
                    "url": chosen}
    elif chosen:
        named = [s for s in subnets if s["name"] == chosen_name]
        selected = named[0] if named else None
    elif default:
        selected = default

    result = {
        "project": project,
        "region": region,
        "subnets": subnets,
        "default_subnet": default["name"] if default else None,
        "subnetwork": (selected.get("url") if chosen_url and selected
                       else f"regions/{region}/subnetworks/{selected['name']}" if selected else None),
        "private_ip_google_access": selected["private_ip_google_access"] if selected else None,
        "external_ips": _effective_ip_policy(call, project),
        "nat": None,
        "verdict": None,
        "notes": [],
    }

    if chosen and not chosen_url and selected is None:
        result["verdict"] = "subnet_not_found"
        result["notes"].append(
            "subnet %r does not exist in %s in %s - pick one of the listed subnets, or pass a "
            "Shared VPC subnet's full URL" % (chosen_name or chosen, region, project)
        )
        if region_note:
            result["notes"].append(region_note)
    elif selected is None:
        if _no_default_subnet_verdict(subnets) == "no_subnets":
            result["verdict"] = "no_subnets"
            result["notes"].append(
                "no subnet exists in %s in %s - stop the log-forwarding setup: this skill never "
                "creates networks; have the user create a subnet outside this skill (or point at "
                "a Shared VPC subnet) and re-run with --enable-log-forwarding, or proceed "
                "metrics-only and add logs later" % (region, project)
            )
        else:
            result["verdict"] = "no_default_network"
            result["notes"].append(
                "no subnet on the `default` network in this region - ask the user which existing "
                "network/subnet the workers should use (a Shared VPC subnet needs its full URL and "
                "the network admin must grant the Dataflow service agent "
                "roles/compute.networkUser); do not create a network from this skill"
            )
            if subnets:
                result["notes"].append("subnets present in the region: " +
                                       ", ".join(f"{s['name']} ({s['network']})" for s in subnets))
    elif result["external_ips"] == "allowed":
        result["verdict"] = "ready"
        result["notes"].append(
            "pass --logs-subnetwork " + str(result["subnetwork"]) + " (ip_configuration stays null)"
        )
        if chosen_url:
            result["notes"].append(
                "Shared VPC subnet URL - its Private Google Access and NAT live in the network "
                "host project; the Dataflow service agent also needs roles/compute.networkUser "
                "on it, granted by the network admin"
            )
    else:
        # forbidden or unknown: private workers, which need Private Google Access and NAT
        external = result["external_ips"]
        network = selected["network"] or "default"
        result["nat"] = _nat_covers_subnet(call, project, region, network, selected["name"])
        if selected["private_ip_google_access"] and result["nat"] == "yes":
            result["verdict"] = "ready_private"
            result["notes"].append(
                "pass --logs-subnetwork " + str(result["subnetwork"]) +
                " --logs-ip-configuration WORKER_IP_PRIVATE"
            )
        else:
            result["verdict"] = "blocked"
            why = []
            if not selected["private_ip_google_access"]:
                why.append("Private Google Access is off on the subnet")
            if result["nat"] != "yes":
                why.append("no NAT gateway on the subnet's network covers it" +
                           " (or coverage could not be read)")
            if external == "unknown":
                why.append("the external-IP org policy could not be read - treat as forbidden")
            result["notes"].append(
                "workers with no external IP cannot start until the network admin enables: "
                + "; ".join(why)
            )
    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


# ---------------------------------------------------------------- check-overlap

def _project_ancestor_ids(call, project: str) -> list[str]:
    page = call(f"{CRM_V1}/projects/{project}:getAncestors", method="POST", payload={})
    return [
        str(entry.get("resourceId", {}).get("id", ""))
        for entry in page.get("ancestor", []) if isinstance(entry, dict)
    ]


def _folder_parent(call, folder: str) -> str:
    body = call(f"{CRM_V2}/folders/{folder}")
    parent = str(body.get("parent", ""))
    return parent.rsplit("/", 1)[-1] if parent.startswith("folders/") else ""


def cmd_check_overlap(args: argparse.Namespace) -> int:
    discover = _load_discover()
    discover._TOKEN = discover.resolve_token()
    call = discover._http_json

    projects = _parse_ids(args.projects)
    folders = [f.rsplit("/", 1)[-1] for f in _parse_ids(args.folders)]

    overlaps = []
    unreadable = []
    for project in projects:
        try:
            ancestors = _project_ancestor_ids(call, project)
        except Exception as error:  # noqa: BLE001 - surfaced, never swallowed
            unreadable.append(project)
            print(f"  ancestors of {project} unreadable ({str(error)[:150]})", file=sys.stderr)
            continue
        for folder in folders:
            if folder in ancestors:
                overlaps.append({"project": project, "inside_folder": folder})

    folder_overlaps = []
    for folder in folders:
        current, steps = folder, 0
        while steps < 10:
            try:
                parent = _folder_parent(call, current)
            except Exception as error:  # noqa: BLE001
                unreadable.append(folder)
                print(f"  parent of folder {current} unreadable ({str(error)[:150]})", file=sys.stderr)
                break
            if not parent:
                break
            if parent in folders and parent != folder:
                folder_overlaps.append({"folder": folder, "inside_folder": parent})
                break
            current = parent
            steps += 1

    result = {
        "overlaps": overlaps,
        "folder_overlaps": folder_overlaps,
        "unreadable": sorted(set(unreadable)),
        "verdict": "overlap" if (overlaps or folder_overlaps) else "ok",
    }
    if result["unreadable"]:
        result["notes"] = [
            "scopes could not be fully checked - confirm with the user that no selected project "
            "sits inside a selected folder before generating"
        ]
    if overlaps or folder_overlaps:
        result["notes"] = result.get("notes", []) + [
            "a folder sink exports every project and subfolder under it, so an inner scope would "
            "send the same logs twice - drop the inner project/folder from --logs-* and re-run"
        ]
    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0 if result["verdict"] == "ok" else 1


# ---------------------------------------------------------------- detect-pipeline

DATAFLOW = "https://dataflow.googleapis.com/v1b3"
PUBSUB = "https://pubsub.googleapis.com/v1"
JOB_NAME = "export-logs-to-datadog-job"


# ---------------------------------------------------------------- rights + suggestion

# What the pipeline file creates in its host project - the control-plane qualification set,
# the GCP analog of Azure's control-plane subscription rights. testIamPermissions is the
# capability probe (the same one discover.py uses), so the suggestion rests on what the
# credential can actually do, not on role names.
LOG_FORWARDING_HOST_PERMISSIONS = [
    "iam.serviceAccounts.create",
    "resourcemanager.projects.setIamPolicy",
    "pubsub.topics.create",
    "pubsub.subscriptions.create",
    "secretmanager.secrets.create",
    "secretmanager.versions.add",
    "storage.buckets.create",
    "storage.buckets.setIamPolicy",
    "dataflow.jobs.create",
    "serviceusage.services.enable",
]
LOG_FORWARDING_SINK_PERMISSIONS = [
    "logging.sinks.create",
]


def _test_project_permissions(discover, project: str, permissions: list[str]) -> tuple[list[str], str]:
    """(missing, status) for one project: status is 'ok', 'missing', or 'unreadable'."""
    try:
        granted = discover.test_project_permissions(project, permissions)
    except Exception as error:  # noqa: BLE001 - unreadable is reported, never guessed
        print(f"  permission probe on {project} failed ({str(error)[:150]})", file=sys.stderr)
        return [], "unreadable"
    missing = [p for p in permissions if p not in granted]
    return missing, ("ok" if not missing else "missing")


def _test_folder_permissions(call, folder: str, permissions: list[str]) -> tuple[list[str], str]:
    """(missing, status) for one folder scope, via CRM v2 testIamPermissions."""
    try:
        page = call(f"{CRM_V2}/folders/{folder}:testIamPermissions",
                    method="POST", payload={"permissions": permissions})
    except Exception as error:  # noqa: BLE001
        print(f"  permission probe on folder {folder} failed ({str(error)[:150]})", file=sys.stderr)
        return [], "unreadable"
    granted = page.get("permissions") if isinstance(page, dict) else []
    missing = [p for p in permissions if p not in (granted or [])]
    return missing, ("ok" if not missing else "missing")


def cmd_check_rights(args: argparse.Namespace) -> int:
    """The privilege gate: which candidate projects qualify to host the pipeline (the
    control-plane role - one host project can forward logs from many projects and folders),
    and whether every forward-from scope can carry its log sink. An empty granted set is a
    legitimate 'missing', never a pass; unreadable is reported, never guessed."""
    discover = _load_discover()
    discover._TOKEN = discover.resolve_token()
    call = discover._http_json

    candidates = _parse_ids(args.host_candidates)
    result = {
        "candidates": [],
        "suggested_host_project": None,
        "sink_scopes": [],
        "verdict": None,
    }
    for project in candidates:
        missing, status = _test_project_permissions(discover, project, LOG_FORWARDING_HOST_PERMISSIONS)
        result["candidates"].append({"project": project, "status": status, "missing": missing})
        if status == "ok" and not result["suggested_host_project"]:
            result["suggested_host_project"] = project
    for project in _parse_ids(args.sink_projects):
        missing, status = _test_project_permissions(discover, project, LOG_FORWARDING_SINK_PERMISSIONS)
        result["sink_scopes"].append({"scope": "project:%s" % project, "status": status, "missing": missing})
    for folder in _parse_ids(args.sink_folders):
        missing, status = _test_folder_permissions(call, folder, LOG_FORWARDING_SINK_PERMISSIONS)
        result["sink_scopes"].append({"scope": "folder:%s" % folder, "status": status, "missing": missing})

    blocking = [c for c in result["candidates"] if c["status"] != "ok"]
    if not result["candidates"] or all(c["status"] == "unreadable" for c in result["candidates"]):
        result["verdict"] = "unreadable"
        result["notes"] = ["the host-project rights could not be probed - surface this; the apply "
                           "will fail loudly if the rights are genuinely missing"]
    elif not result["suggested_host_project"]:
        result["verdict"] = "missing_host_permissions"
        result["notes"] = [
            "no candidate project can host the pipeline (missing rights listed per project) - "
            "skip log forwarding: proceed metrics-only, ask for the rights, and re-run with "
            "--enable-log-forwarding once they are granted"
        ]
    elif any(s["status"] == "missing" for s in result["sink_scopes"]):
        result["verdict"] = "missing_sink_permissions"
        result["notes"] = [
            "some forward-from scopes cannot carry their log sink (missing rights listed) - "
            "drop those scopes or skip log forwarding: proceed metrics-only and re-run once the "
            "rights are granted"
        ]
    elif any(s["status"] == "unreadable" for s in result["sink_scopes"]):
        result["verdict"] = "unreadable"
        result["notes"] = ["some forward-from scopes could not be probed - surface this before generating"]
    else:
        result["verdict"] = "ok"
        result["notes"] = [
            "suggested pipeline host project: %s (qualifies; the first qualifying candidate)" % result["suggested_host_project"]
        ]
    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0 if result["verdict"] in ("ok", "unreadable") else 1


PIPELINE_TOPIC = "export-logs-to-datadog-topic"
PIPELINE_BUCKET_PREFIX = "dataflow-temp"


def _artifact_exists(call, url: str) -> str:
    """'yes', 'no', or 'unknown' for one existence GET."""
    try:
        call(url)
    except Exception as error:  # noqa: BLE001
        text = str(error)
        return "unknown" if "404" not in text and "403" not in text else ("no" if "404" in text else "unknown")
    return "yes"


def cmd_detect_pipeline(args: argparse.Namespace) -> int:
    """Read-only: does a log-forwarding pipeline already exist in a project? The generated file
    uses fixed names, so an existing job/topic/bucket means a pipeline is already forwarding -
    a second one would double-ingest the same logs. Surface it; adoption and cleanup are a
    user decision, never a silent overwrite."""
    discover = _load_discover()
    discover._TOKEN = discover.resolve_token()
    call = discover._http_json

    project, region = args.project, args.region
    artifacts = {}
    job = "unknown"
    try:
        page = call(f"{DATAFLOW}/projects/{project}/locations/{region}/jobs?filter=ALL")
        jobs = [j for j in page.get("jobs", []) if isinstance(j, dict) and j.get("name") == JOB_NAME]
        job = "yes" if jobs else "no"
    except Exception as error:  # noqa: BLE001
        print(f"  dataflow job listing failed ({str(error)[:150]})", file=sys.stderr)
    artifacts["dataflow_job"] = job
    artifacts["pubsub_topic"] = _artifact_exists(
        call, f"{PUBSUB}/projects/{project}/topics/{PIPELINE_TOPIC}")
    artifacts["staging_bucket"] = _artifact_exists(
        call, f"https://storage.googleapis.com/storage/v1/b/{PIPELINE_BUCKET_PREFIX}-{project}")
    existing = [name for name, state in artifacts.items() if state == "yes"]
    result = {
        "project": project,
        "region": region,
        "artifacts": artifacts,
        "existing": bool(existing),
        "existing_names": existing,
        "verdict": "existing" if existing else ("unknown" if "unknown" in artifacts.values() else "none"),
    }
    if result["verdict"] == "existing":
        result["notes"] = [
            "a log-forwarding pipeline already exists here (%s) - do not generate a second one: "
            "if it already forwards these scopes, keep it (re-run verify --logs against it); if it "
            "is leftover and unwanted, remove it by hand first; never overwrite silently" % ", ".join(existing)
        ]
    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


def cmd_suggest(args: argparse.Namespace) -> int:
    """Everything the log-forwarding questions need, gathered BEFORE they are asked - the GCP
    analog of the Azure skill's suggest-lfo. One read-only run answers: which candidate
    projects qualify to host the pipeline (capability-probed - the control-plane role, since
    one host project can forward logs from many projects and folders), whether the forward-from
    scopes can carry their sinks, whether a pipeline already exists in a candidate, where the
    workers can run (network verdict), and whether the scopes overlap. The overall verdict
    names the skip condition: on 'missing_*' the flow proceeds metrics-only and logs are added
    by re-running with --enable-log-forwarding once the rights are granted."""
    discover = _load_discover()
    discover._TOKEN = discover.resolve_token()
    call = discover._http_json

    host_candidates = [args.host_project] + _parse_ids(args.projects)
    seen, candidates = set(), []
    for project in host_candidates:
        if project and project not in seen:
            seen.add(project)
            candidates.append(project)

    rights = {"candidates": [], "suggested_host_project": None, "sink_scopes": []}
    for project in candidates:
        missing, status = _test_project_permissions(discover, project, LOG_FORWARDING_HOST_PERMISSIONS)
        rights["candidates"].append({"project": project, "status": status, "missing": missing})
        if status == "ok" and not rights["suggested_host_project"]:
            rights["suggested_host_project"] = project
    for project in _parse_ids(args.projects):
        missing, status = _test_project_permissions(discover, project, LOG_FORWARDING_SINK_PERMISSIONS)
        rights["sink_scopes"].append({"scope": "project:%s" % project, "status": status, "missing": missing})
    for folder in _parse_ids(args.folders):
        missing, status = _test_folder_permissions(call, folder, LOG_FORWARDING_SINK_PERMISSIONS)
        rights["sink_scopes"].append({"scope": "folder:%s" % folder, "status": status, "missing": missing})

    pipelines = []
    for project in candidates:
        artifacts = {}
        try:
            page = call(f"{DATAFLOW}/projects/{project}/locations/{args.region}/jobs?filter=ALL")
            jobs = [j for j in page.get("jobs", []) if isinstance(j, dict) and j.get("name") == JOB_NAME]
            artifacts["dataflow_job"] = "yes" if jobs else "no"
        except Exception as error:  # noqa: BLE001
            print(f"  dataflow job listing failed for {project} ({str(error)[:150]})", file=sys.stderr)
            artifacts["dataflow_job"] = "unknown"
        artifacts["pubsub_topic"] = _artifact_exists(
            call, f"{PUBSUB}/projects/{project}/topics/{PIPELINE_TOPIC}")
        existing = [name for name, state in artifacts.items() if state == "yes"]
        if existing:
            pipelines.append({"project": project, "existing_names": existing})

    network_probe_project = rights["suggested_host_project"] or args.host_project
    network_args = argparse.Namespace(project=network_probe_project, region=args.region,
                                      subnetwork=getattr(args, "subnetwork", "") or "")
    _, network_text = _run_capture_return(cmd_network_check, network_args)
    try:
        network = json.loads(network_text)
    except ValueError:
        why = network_text.strip()[:200] or "it failed before printing anything"
        network = {"verdict": "unknown",
                   "notes": ["the network check could not run (%s) - surface this before generating" % why]}

    overlap_code, overlap_json = _run_capture_return(
        cmd_check_overlap, argparse.Namespace(projects=args.projects, folders=args.folders))
    try:
        overlap = json.loads(overlap_json)
    except ValueError:
        overlap = {"verdict": "unknown"}

    result = {
        "region": args.region,
        "candidates": rights["candidates"],
        "suggested_host_project": rights["suggested_host_project"],
        "sink_scopes": rights["sink_scopes"],
        "existing_pipelines": pipelines,
        "network": network,
        "overlap": overlap,
        "verdict": None,
        "notes": [],
    }
    unreadable = all(c["status"] == "unreadable" for c in rights["candidates"]) or not rights["candidates"]
    if unreadable:
        result["verdict"] = "unreadable"
        result["notes"].append("the host-project rights could not be probed - surface this; the apply "
                               "will fail loudly if the rights are genuinely missing")
    elif not rights["suggested_host_project"]:
        result["verdict"] = "missing_host_permissions"
        result["notes"].append("no candidate project can host the pipeline (missing rights listed) - "
                               "skip log forwarding: proceed metrics-only, ask for the rights, and "
                               "re-run with --enable-log-forwarding once they are granted")
        if network.get("verdict") == "no_subnets":
            result["notes"].append(
                "no subnet exists in the region either - tell the user they need to set up a VPC "
                "subnet and get the missing rights first, then ask whether to proceed metrics-only "
                "now"
            )
    elif any(s["status"] == "missing" for s in rights["sink_scopes"]):
        result["verdict"] = "missing_sink_permissions"
        result["notes"].append("some forward-from scopes cannot carry their log sink - log "
                               "forwarding is enabled on every monitored project or not at all, "
                               "so skip it entirely (ask whether to proceed metrics-only), get "
                               "the rights for the listed scopes, and re-run with "
                               "--enable-log-forwarding once they are granted")
    elif pipelines:
        result["verdict"] = "existing_pipeline"
        result["notes"].append("a pipeline already exists in %s - do not generate a second one; keep "
                               "it, or remove it by hand first, never overwrite silently"
                               % ", ".join(p["project"] for p in pipelines))
    elif overlap.get("verdict") == "overlap":
        result["verdict"] = "overlap"
        result["notes"] += overlap.get("notes", [])
    else:
        result["verdict"] = "ready" if network.get("verdict") in ("ready", "ready_private") else network.get("verdict", "unknown")
        if result["verdict"] in ("ready", "ready_private"):
            result["notes"].append(
                "suggested pipeline host project: %s; pass --logs-host-project %s"
                % (rights["suggested_host_project"], rights["suggested_host_project"]))
            result["notes"].append(
                "pass --logs-subnetwork %s%s"
                % (network.get("subnetwork") or "?",
                   " --logs-ip-configuration WORKER_IP_PRIVATE" if network.get("verdict") == "ready_private" else ""))
        else:
            result["notes"] += network.get("notes", [])
    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


def _run_capture_return(func, args) -> tuple[int, str]:
    """Run one logs.py command function with stdout/stderr captured, returning (code, text).
    Any failure - a die() or an API error - degrades to code 1 with whatever was captured,
    so the composed suggest verdict reports the sub-check as unknown instead of dying."""
    import contextlib
    import io
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(io.StringIO()):
        try:
            code = func(args)
        except SystemExit as exit_request:
            code = exit_request.code
        except Exception:  # noqa: BLE001 - the sub-verdict becomes "unknown", never fatal
            code = 1
    return code or 0, buffer.getvalue()


# ---------------------------------------------------------------- region suggestion

def _instance_region_counts(pages: list) -> dict:
    """Count running GCE instances per region from compute.instances.aggregatedList pages:
    items are keyed 'zones/<region>-<zone>', and the region is where the logs come from."""
    counts: dict = {}
    for page in pages if isinstance(pages, list) else [pages]:
        if not isinstance(page, dict):
            continue
        items = page.get("items", {})
        if not isinstance(items, dict):
            continue
        for key, entry in items.items():
            if not isinstance(key, str) or not key.startswith("zones/") or not isinstance(entry, dict):
                continue
            region = key.split("/")[1].rsplit("-", 1)[0]
            instances = entry.get("instances", [])
            if isinstance(instances, list):
                counts.setdefault(region, 0)
                counts[region] += len(instances)
    return counts


def _subnet_region_map(pages: list) -> dict:
    """Map region -> [{name, network}] from compute subnetworks aggregatedList pages: items
    are keyed 'regions/<region>' with a 'subnetworks' list - the same shape the instance
    counting uses, so the Dataflow region can be suggested from where a usable subnet
    already exists when no instances pin it down."""
    subnets: dict = {}
    for page in pages if isinstance(pages, list) else [pages]:
        if not isinstance(page, dict):
            continue
        items = page.get("items", {})
        if not isinstance(items, dict):
            continue
        for key, entry in items.items():
            if not isinstance(key, str) or not key.startswith("regions/") or not isinstance(entry, dict):
                continue
            region = key.split("/", 1)[1]
            for subnet in entry.get("subnetworks", []) or []:
                if not isinstance(subnet, dict):
                    continue
                subnets.setdefault(region, []).append({
                    "name": subnet.get("name", ""),
                    "network": str(subnet.get("network", "")).rsplit("/", 1)[-1],
                })
    return subnets


def _paginated(call, url: str) -> list:
    pages, token = [], ""
    while True:
        paged_url = url + ("?pageToken=" + token if token else "")
        pages.append(call(paged_url))
        token = pages[-1].get("nextPageToken", "") if isinstance(pages[-1], dict) else ""
        if not token:
            return pages


def _recommended_subnet(subnets_by_region: dict, instance_counts: dict) -> dict | None:
    """The subnet to recommend to the user: the one in the region with the most instances
    (the logs are generated there, and the Dataflow job runs in the subnet's region). A
    single subnet recommends itself; several with no instance data recommend none - the
    user picks from the list and the region follows the choice."""
    all_subnets = [subnet for subs in subnets_by_region.values() for subnet in subs]
    if not all_subnets:
        return None
    if len(all_subnets) == 1:
        region = next(r for r, subs in subnets_by_region.items() if subs)
        return {"region": region, **all_subnets[0]}
    populated = {region: count for region, count in instance_counts.items() if count > 0}
    if populated:
        best_region = max(populated.items(), key=lambda kv: (kv[1], kv[0]))[0]
        if best_region in subnets_by_region:
            return {"region": best_region, **sorted(subnets_by_region[best_region],
                                                    key=lambda s: s["name"])[0]}
    return None


def cmd_suggest_subnet(args: argparse.Namespace) -> int:
    """The subnet suggestion for the Dataflow pipeline, probed read-only BEFORE the subnet
    question. The host project is already settled (Phase 1), the pipeline runs in it, and
    workers can only attach to one of ITS subnets (or a Shared VPC subnet from elsewhere) -
    so this probes the host project only: its pipeline-host rights and its subnets across
    all regions. The forward-from projects are used solely for the instance-count
    tiebreak (where the logs are generated). Missing rights or no subnet on the host is the
    stop with the metrics-only ask; otherwise the listed subnets become the options, and
    the chosen subnet's region IS the pipeline region - derived, never asked."""
    discover = _load_discover()
    discover._TOKEN = discover.resolve_token()
    call = discover._http_json

    host = args.host_project
    missing, status = _test_project_permissions(discover, host, LOG_FORWARDING_HOST_PERMISSIONS)
    host_subnets = {}
    try:
        pages = _paginated(call, f"{COMPUTE}/projects/{host}/aggregated/subnetworks")
    except Exception as error:  # noqa: BLE001 - unreadable subnets are a warning
        print(f"  subnet listing failed in {host} ({str(error)[:150]})", file=sys.stderr)
    else:
        host_subnets = _subnet_region_map(pages)

    counts = {}
    for project in [host] + _parse_ids(args.projects):
        if not project:
            continue
        try:
            pages = _paginated(call, f"{COMPUTE}/projects/{project}/aggregated/instances")
        except Exception:  # noqa: BLE001 - instance counts only break the recommendation tie
            continue
        for region, count in _instance_region_counts(pages).items():
            counts[region] = counts.get(region, 0) + count

    result = {"host": {"project": host, "status": status, "missing": missing,
                       "subnet_count": sum(len(subs) for subs in host_subnets.values())},
              "subnets": [{"region": region, "name": s["name"], "network": s["network"]}
                          for region, subs in sorted(host_subnets.items()) for s in subs],
              "instance_region_counts": {region: count for region, count in
                                         sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])) if count > 0},
              "suggested_subnet": None, "verdict": None, "notes": []}
    if status != "ok":
        result["verdict"] = "missing_host_permissions"
        result["notes"].append("the host project cannot host the pipeline (missing rights listed) - "
                               "ask for the rights; logs are added later by re-running with "
                               "--enable-log-forwarding (a different project can be named as the "
                               "pipeline host, and its rights are then probed)")
        if not result["subnets"]:
            result["notes"].append(
                "the host project has no subnet either - tell the user they need to set up a VPC "
                "subnet and get the permission first, then ask whether to proceed metrics-only now"
            )
    elif not host_subnets:
        result["verdict"] = "no_subnets"
        result["notes"].append(
            "the host project has no subnet in any region - stop the log-forwarding setup: this "
            "skill never creates networks; have the user create a subnet in the host project "
            "(or point at a Shared VPC subnet) and re-run, or ask whether to proceed "
            "metrics-only now"
        )
    else:
        result["verdict"] = "subnets"
        recommended = _recommended_subnet(host_subnets, counts)
        if recommended:
            result["suggested_subnet"] = recommended
            if result["instance_region_counts"]:
                busiest = max(result["instance_region_counts"], key=result["instance_region_counts"].get)
                why = "%s is the busiest instance region across the candidate projects" % busiest
            else:
                why = "no instances found anywhere, and it is the only subnet"
            result["notes"].append(
                "suggested subnet: %s (%s) in %s - the host project has %s subnet(s); %s" % (
                    recommended["name"], recommended["network"], recommended["region"],
                    len(result["subnets"]), why)
            )
        else:
            result["notes"].append(
                "%d subnets in %s and no instance data to prefer one - list them for the user "
                "to pick; the region follows the choice" % (len(result["subnets"]), host)
            )
        result["notes"].append(
            "the chosen subnet's region is the pipeline region - derived from the choice, "
            "never asked as a separate question"
        )
    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


# ---------------------------------------------------------------- CLI wiring

def main() -> None:
    parser = argparse.ArgumentParser(prog="logs.py", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    net = sub.add_parser("network-check", help="where Dataflow workers can run (JSON verdict)")
    net.add_argument("--project", required=True, help="host project for the pipeline")
    net.add_argument("--region", required=True, help="GCP region for the Dataflow job")
    net.add_argument("--subnetwork", default="", help="the chosen subnet - its name, the regional path this check prints (regions/<REGION>/subnetworks/<NAME>), or a Shared VPC subnet's full URL (without it the `default` network's subnet is used)")
    net.set_defaults(func=cmd_network_check)

    overlap = sub.add_parser("check-overlap", help="reject overlapping log-forwarding scopes (JSON)")
    overlap.add_argument("--projects", default="", help="comma-separated project ids")
    overlap.add_argument("--folders", default="", help="comma-separated folder ids")
    overlap.set_defaults(func=cmd_check_overlap)

    rights = sub.add_parser("check-rights", help="which projects qualify to host the pipeline (control plane) and which sink scopes are writable (JSON)")
    rights.add_argument("--host-candidates", default="", dest="host_candidates",
                        help="comma-separated candidate host projects (the integration host plus the forward-from projects)")
    rights.add_argument("--sink-projects", default="", dest="sink_projects", help="comma-separated forward-from project ids")
    rights.add_argument("--sink-folders", default="", dest="sink_folders", help="comma-separated forward-from folder ids")
    rights.set_defaults(func=cmd_check_rights)

    pipeline = sub.add_parser("detect-pipeline", help="does a log-forwarding pipeline already exist in a project (JSON)")
    pipeline.add_argument("--project", required=True, help="candidate host project")
    pipeline.add_argument("--region", required=True, help="GCP region")
    pipeline.set_defaults(func=cmd_detect_pipeline)

    region = sub.add_parser("suggest-subnet", help="the subnet suggestion before the question: the host project's pipeline-host rights and its subnets across all regions (workers attach to one of ITS subnets - or a Shared VPC subnet), with the forward-from projects used only for the instance-count tiebreak (JSON); the chosen subnet's region is the pipeline region")
    region.add_argument("--host-project", required=True, dest="host_project", help="the host project (Phase 1's answer - the pipeline runs in it)")
    region.add_argument("--projects", default="", help="comma-separated forward-from project ids, used only for the instance-region tiebreak")
    region.set_defaults(func=cmd_suggest_subnet)

    suggest = sub.add_parser("suggest", help="everything the log questions need, gathered before they are asked (JSON)")
    suggest.add_argument("--host-project", required=True, dest="host_project",
                         help="the integration host project (first control-plane candidate)")
    suggest.add_argument("--region", required=True, help="GCP region for the pipeline (derived from the chosen subnet)")
    suggest.add_argument("--subnetwork", default="", dest="subnetwork", help="the chosen subnet - its name, the regional path the verdict prints (regions/<REGION>/subnetworks/<NAME>), or a Shared VPC full URL - checked by the network verdict")
    suggest.add_argument("--projects", default="", help="comma-separated forward-from project ids (default candidates)")
    suggest.add_argument("--folders", default="", help="comma-separated forward-from folder ids")
    suggest.set_defaults(func=cmd_suggest)

    args = parser.parse_args()
    try:
        return args.func(args)
    except SystemExit:
        raise
    except Exception as error:  # noqa: BLE001 - a CLI reports failures, never tracebacks
        print(f"✗ {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
