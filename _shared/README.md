# `_shared/`: one copy of what every integration skill repeats

The pup preflight, the pup client, account matching and the terminal
credential prompt live here once. A skill names the file it wants by its
path from the root of this repository:

```markdown
Read `_shared/references/pup-preflight.md` in full.
`scripts/setup.py` imports `_shared/scripts/_pup.py`.
```

ai-setup-cli resolves a path beginning with `_shared/` against the repository
root instead of the skill's own directory
(`src/lib/ProductConfig.ts`, `fetchAgentSkill`). A shared script installs
flat in the skill's script directory, next to its `setup.py`, so
`import _pup` works unchanged. Nothing is copied into the skill's directory
in this repository.

A reader that does not go through ai-setup-cli gets the same file from its
raw URL, which is why each skill names that URL as the fallback:
`https://raw.githubusercontent.com/datadog-labs/agent-skills/main/_shared/<path>`.

## Adding a new integration skill

1. Create `dd-<vendor>-integration/` with `SKILL.md` and `scripts/setup.py`.
2. **Name every shared file literally in `SKILL.md`,** with its `_shared/`
   prefix. This is not cosmetic: ai-setup-cli finds a skill's references and
   scripts by matching their paths in the prose, so a module the prose never
   mentions is never downloaded and the skill dies with
   `ModuleNotFoundError` on the user's machine. `dd-nebius-integration`
   shipped exactly that bug. What a pup skill normally names:
   - `_shared/references/pup-preflight.md` and `_shared/scripts/_pup.py`
   - `_shared/scripts/_accounts.py` if it registers an account
   - `_shared/scripts/_credentials.py` if it reads a token from the terminal
3. Keep local: the vendor credential flow, the registration payload and
   endpoint, vendor error codes, and `_account_summary` (it reads the
   `attributes.settings` keys of one integration's own schema, such as
   `ccm_enabled`).
4. Run the checks:

   ```bash
   python3 -m pytest _shared/
   cargo test
   ```

   `tests/embedded_skills.rs::every_shared_file_a_skill_names_exists` fails
   if a `SKILL.md` names a shared file that is not here. **This repository
   has no CI** (`.github/` holds only `CODEOWNERS`), so nothing runs
   `cargo test` for you.

### Registering a vendor with `_credentials.py`

`Vendor` has no default `token_pattern`, deliberately: it is the only check
on the shape of the secret, and a permissive pattern would let a bad
credential through to be reported much later as a confusing failure at
account registration. Give the real pattern, not `.+`.

## Changing a shared file

Edit it here and commit. Every skill that names it picks the change up on its
next install, so read the consumers first: a signature change breaks all of
them at once.

## Line budget

A pup integration skill with a `SKILL.md` over ~350 lines, or a `setup.py`
over ~500, usually means something in it belongs here. For reference,
`dd-coreweave-integration` is 232 lines of `SKILL.md` and 412 lines of its
own `setup.py`. Check before adding.
