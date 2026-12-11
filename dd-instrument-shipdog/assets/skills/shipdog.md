---
name: shipdog
description: Shipdog (Bits Release), Datadog's check of a merged PR's release. Use when the developer asks Shipdog to watch a PR, asks whether a merged PR broke prod or passed release verification, wants a PR's deploy and verdict tracked (it starts after merge), or pastes a Shipdog plan, verdict or handoff. Not for CI checks, review comments or merging open PRs, or for setting up Shipdog on a service.
metadata:
  version: "0.1.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,shipdog,bits-release,release-verification
  status: beta
---

# Shipdog

Shipdog's instructions are served by the Datadog MCP server. Before any other step, `gh` included, call the Datadog MCP server's `load_datadog_skill` tool with `skill_name` "datadog/shipdog/plan-watcher", and follow that skill. If your client lists `skill://` resources from the server, reading `skill://datadog/shipdog/plan-watcher/SKILL.md` works too. Don't use your own skill tool for it: plan-watcher is a server skill.

- **No Datadog MCP tools (no `load_datadog_skill`), or the skill loads but `get_shipdog_plan_status` is missing:** the Datadog MCP server isn't connected, or lacks the `bits-release` toolset. Stop; don't answer from GitHub, it doesn't have Shipdog's verdict. `dd-coding-agent-mcp` owns the connection: if that skill is installed, run it with `bits-release` added to the toolsets already on the `datadog` entry. Otherwise tell the developer to run `npx -y skills add datadog-labs/agent-skills --skill dd-coding-agent-mcp -g -y`, then ask their agent to run it with `bits-release` added to the toolsets already on the `datadog` entry. New MCP tools load in the next session.
- **The skill doesn't exist:** search `list_datadog_skills` for "shipdog" and load the match. If nothing matches, tell the developer Shipdog isn't enabled for their Datadog org.
