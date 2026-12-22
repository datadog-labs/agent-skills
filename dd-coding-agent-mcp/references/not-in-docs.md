# Not in the docs

- **Keys are environment references, never values.** Write a reference to `DD_API_KEY` and `DD_APP_KEY` in the client's syntax, not the key itself:
  - Claude Code: `'DD-API-KEY: ${DD_API_KEY}'` (single quotes, so the name lands in the file).
  - OpenCode: `"DD-API-KEY": "{env:DD_API_KEY}"`.
- **Claude Code plugin:** it reads `DD_MCP_DOMAIN` and `DD_MCP_TOOLSETS` from Claude Code's launch environment, and a nonempty value there wins over any default you edit, even after `/reload-plugins`. Check for them first; if set, ask the user to change them and restart Claude Code.
