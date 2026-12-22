---
name: dd-coding-agent-mcp
description: Set up the user's coding agents (Claude Code, Codex, Gemini CLI, OpenCode, Cursor, Copilot CLI) for Datadog by connecting the Datadog MCP server with the right toolsets and installing skills. Use when the user wants Datadog tools in their agent, or another skill needs missing MCP tools or has a skill to install. Not for building MCP servers.
metadata:
  version: "0.6.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,mcp,skills,onboarding,coding-agent
  status: beta
---

# Set up coding agents for Datadog

Connect the Datadog MCP server, install skills, or both, as the user or calling skill asks. You only write config and copy files, so you don't need Datadog MCP tools yourself. The user reloads and signs in afterward.

## Connect the MCP server

1. **Find the coding agents.** Look for each client's CLI on `PATH` (`claude`, `codex`, `gemini`, `opencode`, `cursor-agent`, `copilot`) and its config (`~/.claude.json`, `~/.codex/`, `~/.gemini/`, `~/.config/opencode/`, `~/.cursor/`, `~/.copilot/`). Configure every one you find, or only the one the user names.
2. **Pick toolsets.** Use the list the user or calling skill gives, adding `core` if it's missing. Otherwise use `all`. Preview toolsets such as `live-debugger` aren't in `all`; they load only when named.
3. **Read the docs.** Fetch https://docs.datadoghq.com/bits_ai/mcp_server/setup/ and follow each client's section, using the client's Datadog plugin when the docs offer one. Also read `references/not-in-docs.md`.
4. **Configure each client.**
   - **Site:** use `DD_SITE`, or ask if it's unset. The endpoint is `https://mcp.<site>/v1/mcp`.
   - **One entry:** edit an existing Datadog entry instead of adding a second, and keep the user's other servers and settings.
   - **Auth:** use sign-in when a person has a browser. Use API keys only when `DD_API_KEY` and `DD_APP_KEY` are already set or the user asks for them.
   - **Codex:** `http_headers` sends values literally, so don't put keys or environment variable references there. Use `datadog` for a new entry. If updating an existing entry, keep its name in both TOML sections below.

     ```toml
     [mcp_servers.datadog]
     url = "https://mcp.<site>/v1/mcp"
     http_headers = { "X-Datadog-MCP-Toolsets" = "<toolsets>" }
     ```

     For browser sign-in, omit the Datadog key headers. Have the user run `codex mcp login <entry-name>` (for example, `codex mcp login datadog`). For key-based auth, add:

     ```toml
     [mcp_servers.datadog.env_http_headers]
     "DD-API-KEY" = "DD_API_KEY"
     "DD-APPLICATION-KEY" = "DD_APP_KEY"
     ```
5. **Check.** Run each client's MCP list command and confirm the Datadog entry is there. With keys, also confirm the server accepts them (HTTP `200`, not `401`/`403`):

   ```sh
   curl -s -o /dev/null -w '%{http_code}\n' -X POST "<URL>" \
     -H "DD-API-KEY: $DD_API_KEY" -H "DD-APPLICATION-KEY: $DD_APP_KEY" \
     -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
     -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"setup-check","version":"1"}}}'
   ```

## Install skills

You get either a skill to copy or the names of datadog-labs skills. Install into every client found in step 1 above.

- **A skill to copy:** a file such as another skill's `assets/skills/<name>.md`, a folder, or text in the conversation. `<name>` is its `name` frontmatter field. Copy it unchanged, with whatever tool you have: a file or text becomes `<name>/SKILL.md`, and a folder is copied whole. If `<name>/` already exists, replace it only when its frontmatter has `author: datadog-labs`; otherwise leave it and say so.

  | Client | User skills folder |
  |---|---|
  | Claude Code | `~/.claude/skills/<name>/` |
  | Codex, Gemini CLI, OpenCode, Cursor, Copilot CLI | `~/.agents/skills/<name>/` |

  Use the project's `.claude/skills/` or `.agents/skills/` only if the user asks.
- **datadog-labs skills by name:** `npx -y skills add datadog-labs/agent-skills --skill <name> [--skill <name> ...] -a <agent> -g -y`, where `<agent>` is `claude-code`, `codex`, `gemini-cli`, `opencode`, `cursor`, or `github-copilot`. Skip a client that already has the skill.

Then check that each `<name>/SKILL.md` exists and starts with its frontmatter, and run the client's skill-list command if it has one.

## Report

1. The toolsets.
2. One line per client: the MCP entry (file or command) and the skills installed (where), or what wasn't done and why: the command and its error, or what was missing.
3. What the user does next. New MCP tools and skills load in the next session, so they reload the client. For sign-in, name the Datadog org to use, the one that owns the project's `DD_API_KEY` if there is one. Sign-in uses whatever org the browser is already in, so use a private window if that's a different org.
4. If the user declined or a write was blocked, stop there and show what to add by hand. For each client: the endpoint, the toolsets, and the config snippet or command from step 4. For skills: the `npx skills add` command above, or the follow-up the calling skill gives.
5. Say "verified" only for checks you ran and saw pass. Never print a key value.
6. If a skill called you, return to it.
