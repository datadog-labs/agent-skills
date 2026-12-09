#!/usr/bin/env python3
"""Discover the GCP organizations, folders and projects a credential can see.

The dd-gcp-integration skill runs this so the user can pick the scope Datadog
should monitor. It resolves a single bearer token, in fallback order:
application-default credentials via the ``google-auth`` package (a browser
login or a service-account key in ``GOOGLE_APPLICATION_CREDENTIALS``), then
``gcloud auth application-default print-access-token`` (browser-ADC machines
got their ADC from gcloud, so this rung serves them even without google-auth
installed), then the ``gcloud`` CLI's own credentials. It then calls the Cloud
Resource Manager REST API directly, so the caller never has to branch on
whether the user has ADC or only CLI credentials.

Run:
    python3 scripts/discover.py orgs
    python3 scripts/discover.py projects
    python3 scripts/discover.py folders
    python3 scripts/discover.py expand-folders --folders 111,222

`projects` keeps only the projects where the credential passes a
`testIamPermissions` check for the selected scope: hosting the service account
(default), or monitoring projects with --scope monitored. Seeing a
project in the credential's visibility says nothing about being allowed to set
up the integration in it - visibility is not admin access - so the plain
visibility-only list is never printed.

Every subcommand prints one JSON object to stdout and nothing else, so the
agent can hand it straight to the user. Failures print a message to stderr and
exit non-zero. `projects` also prints a one-line human summary of the check to
stderr; stdout stays parseable JSON.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

# Cloud Resource Manager endpoints. v1 covers organization search and project
# listing; folder search only exists in v2.
ORG_SEARCH_URL = "https://cloudresourcemanager.googleapis.com/v1/organizations:search"
PROJECTS_URL = "https://cloudresourcemanager.googleapis.com/v1/projects"
FOLDER_SEARCH_URL = "https://cloudresourcemanager.googleapis.com/v2/folders:search"

# Monitored projects need API enablement and project IAM policy access. Only the
# host also needs service-account creation and policy access for delegate binding.
MONITORED_PROJECT_PERMISSIONS = [
    "serviceusage.services.list",
    "serviceusage.services.enable",
    "resourcemanager.projects.getIamPolicy",
    "resourcemanager.projects.setIamPolicy",
]
SETUP_PERMISSIONS = MONITORED_PROJECT_PERMISSIONS + [
    "iam.serviceAccounts.create",
    "iam.serviceAccounts.getIamPolicy",
    "iam.serviceAccounts.setIamPolicy",
]

# testIamPermissions calls are cheap; a pool keeps the per-project check fast
# even when the credential can see hundreds of projects.
PERMISSION_WORKERS = 10

# Discovery responses are small, so a short bound is enough and keeps a wedged
# request from hanging the whole setup conversation.
REQUEST_TIMEOUT = 30  # seconds for each HTTP request
GCLOUD_TIMEOUT = 30  # seconds for each gcloud token fallback

# Set once in main() so the HTTP layer can attach it. The token stays in this
# process: it is never printed and never becomes an argument of any command.
_TOKEN = ""

try:  # google-auth is the preferred credential source; gcloud is the fallback.
    import google.auth as _google_auth
    from google.auth.transport.requests import Request as _GoogleRequest
except ImportError:  # google-auth or its Requests transport is missing
    _google_auth = None
    _GoogleRequest = None


class DiscoveryError(Exception):
    """A failure whose message is meant to be shown to the user as-is."""


def _google_auth_token():
    """Return an access token from application-default credentials, or ""."""
    if _google_auth is None:
        return ""
    try:
        credentials, _project = _google_auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform.read-only"]
        )
        if not credentials.valid or not credentials.token:
            credentials.refresh(_GoogleRequest())
        return credentials.token or ""
    except Exception:
        # Any ADC problem (no ADC file, unreadable key, metadata unreachable)
        # falls through to the gcloud fallback instead of aborting here.
        return ""


def _gcloud_stdout(*args):
    """Return trimmed stdout from `gcloud <args>`, or "" when it fails."""
    try:
        proc = subprocess.run(
            ["gcloud", *args],
            capture_output=True,
            text=True,
            timeout=GCLOUD_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


def _gcloud_adc_token():
    """Return an ADC access token minted by gcloud, or "" when unavailable."""
    # A machine whose ADC came from `gcloud auth application-default login`
    # has gcloud installed by definition, so this rung serves ADC users that
    # lack the google-auth package.
    return _gcloud_stdout("auth", "application-default", "print-access-token")


def _gcloud_cli_token():
    """Return a token from the gcloud CLI's own credential store, or ""."""
    return _gcloud_stdout("auth", "print-access-token")


def resolve_token():
    """Return a bearer token, trying ADC first and the gcloud CLI last.

    Order: google-auth ADC, then gcloud's application-default token, then the
    gcloud CLI's own credentials. Raises DiscoveryError naming the fixes when
    no source is available.
    """
    token = _google_auth_token()
    if token:
        return token
    token = _gcloud_adc_token()
    if token:
        return token
    token = _gcloud_cli_token()
    if token:
        return token
    raise DiscoveryError(
        "no Google credentials found. Fix one of the following and re-run:\n"
        "  - python3 -m pip install 'google-auth[requests]', then run "
        "`gcloud auth application-default login` (or point "
        "GOOGLE_APPLICATION_CREDENTIALS at a service-account key file)\n"
        "  - install the gcloud CLI and run `gcloud auth application-default login` "
        "(ADC) or `gcloud auth login` (CLI credentials)"
    )


def _http_json(url, method="GET", payload=None, timeout=REQUEST_TIMEOUT):
    """Perform one authenticated JSON request and return the decoded body.

    The bearer token goes into a header built in this process, so it never
    reaches a command line or a log.
    """
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Authorization", "Bearer " + _TOKEN)
    request.add_header("Accept", "application/json")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace") if exc.fp else ""
        raise DiscoveryError(
            "HTTP {code} from {url}\n{detail}\n"
            "Check that the credential can list organizations, folders and "
            "projects, and that the Cloud Resource Manager API is enabled.".format(
                code=exc.code, url=url, detail=detail[:500]
            )
        ) from exc
    except urllib.error.URLError as exc:
        raise DiscoveryError(
            "could not reach {url}: {reason}".format(url=url, reason=exc.reason)
        ) from exc
    try:
        return json.loads(body)
    except ValueError as exc:
        raise DiscoveryError(
            "unexpected non-JSON response from {url}: {body}".format(
                url=url, body=body[:200]
            )
        ) from exc


def _records(value, key):
    """Return the list of dicts under `key`, ignoring anything malformed."""
    if not isinstance(value, dict):
        return []
    items = value.get(key)
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def _next_token(value):
    """Return the page token from a search/list response, or ""."""
    return value.get("nextPageToken", "") if isinstance(value, dict) else ""


def list_organizations(transport=None):
    """Return every organization the credential can search (paginated)."""
    call = transport or _http_json
    organizations = []
    page_token = ""
    while True:
        body = {"pageToken": page_token} if page_token else {}
        page = call(ORG_SEARCH_URL, method="POST", payload=body)
        organizations.extend(_records(page, "organizations"))
        page_token = _next_token(page)
        if not page_token:
            break
    return [
        {"name": org.get("name", ""), "displayName": org.get("displayName", "")}
        for org in organizations
    ]


def list_projects(transport=None):
    """Return every active project, excluding Google-managed `sys-*` projects."""
    call = transport or _http_json
    projects = []
    page_token = ""
    while True:
        params = {"filter": "lifecycleState:ACTIVE"}
        if page_token:
            params["pageToken"] = page_token
        page = call(PROJECTS_URL + "?" + urllib.parse.urlencode(params), method="GET")
        for project in _records(page, "projects"):
            if str(project.get("projectId", "")).startswith("sys-"):
                continue  # sys-* are Google's own internal projects
            projects.append(
                {
                    "projectId": project.get("projectId", ""),
                    "displayName": project.get("name", ""),
                    "parent": project.get("parent", {}),
                }
            )
        page_token = _next_token(page)
        if not page_token:
            break
    return projects


def test_project_permissions(project_id, permissions, transport=None):
    """Return the subset of `permissions` the credential has on `project_id`.

    Raises DiscoveryError on an HTTP or transport failure; a project the
    credential can see but has no role on yields an empty list, not an error
    - that is exactly the case the caller filters on.
    """
    call = transport or _http_json
    url = "https://cloudresourcemanager.googleapis.com/v1/projects/{}:testIamPermissions".format(
        urllib.parse.quote(str(project_id), safe="")
    )
    page = call(url, method="POST", payload={"permissions": list(permissions)})
    granted = page.get("permissions") if isinstance(page, dict) else None
    if not isinstance(granted, list):
        return []
    return [item for item in granted if isinstance(item, str)]


def permitted_projects(projects, permissions, transport=None):
    """Return (usable projects, stats dict) via concurrent testIamPermissions.

    `projects` comes straight from list_projects(); a project is usable when the
    credential holds every permission in `permissions` on it. A check that fails
    (network error, API hiccup) counts the project as not usable rather than
    aborting the whole discovery: one flaky request should not hide the
    projects that did answer.
    """
    stats = {"checked": len(projects), "permitted": 0, "lacking": 0, "errors": 0}
    if not projects:
        return [], stats

    def check(project):
        try:
            granted = test_project_permissions(
                project["projectId"], permissions, transport=transport
            )
        except DiscoveryError:
            return project, None
        return project, set(granted) >= set(permissions)

    usable = []
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=min(PERMISSION_WORKERS, len(projects))
    ) as pool:
        for project, verdict in pool.map(check, projects):
            if verdict is None:
                stats["errors"] += 1
            elif verdict:
                usable.append(project)
                stats["permitted"] += 1
            else:
                stats["lacking"] += 1
    return usable, stats


def list_folders(transport=None):
    """Return every active folder the credential can search (paginated)."""
    call = transport or _http_json
    folders = []
    page_token = ""
    while True:
        body = {"query": "lifecycleState=ACTIVE"}
        if page_token:
            body["pageToken"] = page_token
        page = call(FOLDER_SEARCH_URL, method="POST", payload=body)
        folders.extend(_records(page, "folders"))
        page_token = _next_token(page)
        if not page_token:
            break
    return [
        {
            "name": folder.get("name", ""),
            "displayName": folder.get("displayName", ""),
            "parent": folder.get("parent", ""),
        }
        for folder in folders
    ]


def _folder_id(value):
    """Return the bare ID from a resource name such as `folders/123` or `123`."""
    return str(value).rsplit("/", 1)[-1]


def _project_folder_id(project):
    """Return the folder a project sits in, or "" when its parent is not a folder."""
    parent = project.get("parent", {})
    if isinstance(parent, dict) and parent.get("type") == "folder":
        return _folder_id(parent.get("id", ""))
    return ""


def _descendant_folder_ids(folders, roots):
    """Return `roots` plus every folder reachable by walking child chains."""
    children = {}
    for folder in folders:
        parent = _folder_id(folder.get("parent", ""))
        child = _folder_id(folder.get("name", ""))
        if parent and child:
            children.setdefault(parent, []).append(child)
    seen = set()
    stack = [str(root) for root in roots]
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        stack.extend(children.get(current, []))
    return seen


def expand_folders(folder_ids, transport=None):
    """Return the descendant folder IDs and the projects directly inside them."""
    call = transport or _http_json
    folders = list_folders(transport=call)
    roots = [_folder_id(folder_id) for folder_id in folder_ids]
    descendants = _descendant_folder_ids(folders, roots)
    projects = [
        project
        for project in list_projects(transport=call)
        if _project_folder_id(project) in descendants
    ]
    return {
        "folder_ids": sorted(descendants),
        "project_ids": sorted(project["projectId"] for project in projects),
    }


def build_parser():
    """Build the argparse parser for the discovery subcommands."""
    parser = argparse.ArgumentParser(
        prog="discover.py",
        description="List the GCP organizations, folders and projects a credential can see.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("orgs", help="list organizations (JSON)")
    projects = subparsers.add_parser(
        "projects",
        help="list active, non-sys projects the credential can actually set "
        "up the integration in (testIamPermissions-filtered, JSON)",
    )
    projects.add_argument(
        "--scope",
        choices=("host", "monitored"),
        default="host",
        help="check host-project permissions (default) or monitored-project permissions",
    )
    projects.add_argument(
        "--permissions",
        default="",
        help="comma-separated permissions to require instead of the setup defaults",
    )
    subparsers.add_parser("folders", help="list active folders (JSON)")
    expand = subparsers.add_parser(
        "expand-folders",
        help="expand folder IDs to their descendant folders and projects (JSON)",
    )
    expand.add_argument(
        "--folders",
        required=True,
        help="comma-separated folder IDs, for example 111,222",
    )
    return parser


def main(argv=None):
    """Resolve a token, run the requested subcommand, print JSON to stdout."""
    global _TOKEN
    args = build_parser().parse_args(argv)
    try:
        _TOKEN = resolve_token()
        if args.command == "orgs":
            result = {"organizations": list_organizations()}
        elif args.command == "projects":
            permissions = [
                part.strip()
                for part in args.permissions.split(",")
                if part.strip()
            ] or (SETUP_PERMISSIONS if args.scope == "host" else MONITORED_PROJECT_PERMISSIONS)
            projects, stats = permitted_projects(list_projects(), permissions)
            print(
                "permission check on {checked} projects: {permitted} usable, "
                "{lacking} missing permissions, {errors} check errors "
                "(required: {perms})".format(perms=", ".join(permissions), **stats),
                file=sys.stderr,
            )
            result = {"projects": projects, "required_permissions": permissions}
        elif args.command == "folders":
            result = {"folders": list_folders()}
        else:
            folder_ids = [part for part in args.folders.split(",") if part.strip()]
            result = expand_folders(folder_ids)
    except DiscoveryError as exc:
        print("error: " + str(exc), file=sys.stderr)
        return 1
    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
