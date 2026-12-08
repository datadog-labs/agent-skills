# `_shared/`: one copy of what every integration skill repeats

## Why the files are vendored, not fetched

ai-setup-cli installs a skill with `fetchAgentSkill`
(`src/lib/ProductConfig.ts:1261`). It accepts a skill name matching
`/^[\w-]+$/` only, so a name containing a slash is rejected, and it builds
every URL as `<base>/<skill-name>/<file>`. A top-level `_shared/` directory
is therefore unreachable from `skillSources`: there is no way to ask for
`_shared/scripts/_pup.py`. Vendoring also keeps `pup setup` and a bare agent
working offline and without a permission prompt.

The copies are generated and carry a banner saying so. Never edit one.

## Adding a new integration skill

1. Create `dd-<vendor>-integration/` with `SKILL.md` and `scripts/setup.py`.
2. Add it to `_shared/manifest.json` with what it consumes:
   - every pup skill: `references/pup-preflight.md`, `scripts/_pup.py`
   - any skill that registers an account: `scripts/_accounts.py`
   - any skill that reads a token from the terminal: `scripts/_credentials.py`
3. Run `python3 _shared/sync.py`.
4. **Name every file in `scripts/` literally in `SKILL.md`.** This is not
   optional and it is not cosmetic: ai-setup-cli finds a skill's scripts by
   matching their paths in the prose, so a module the prose never mentions is
   never downloaded, and the skill dies with `ModuleNotFoundError` on the
   user's machine. `dd-nebius-integration` shipped exactly that bug.
5. Keep local: the vendor credential flow, the registration payload and
   endpoint, vendor error codes, and `_account_summary` (it reads the
   `attributes.settings` keys of one integration's own schema, such as
   `ccm_enabled`).
6. Run the checks:

   ```bash
   python3 _shared/sync.py --check
   python3 -m pytest _shared/
   cargo test
   ```

### Registering a vendor with `_credentials.py`

`Vendor` has no default `token_pattern`, deliberately: it is the only check
on the shape of the secret, and a permissive pattern would let a bad
credential through to be reported much later as a confusing failure at
account registration. Give the real pattern, not `.+`.

## Changing a shared file

Edit `_shared/<path>`, run `python3 _shared/sync.py`, and commit the shared
file together with every regenerated copy.
`tests/embedded_skills.rs::vendored_shared_files_match_their_source` fails if
you commit one without the other, but **this repository has no CI**
(`.github/` holds only `CODEOWNERS`), so nothing runs `cargo test` for you.
Until a workflow exists, that test is a check you have to run yourself.

## Line budget

A pup integration skill with a `SKILL.md` over ~350 lines, or a `setup.py`
over ~500, usually means something in it belongs here. For reference, after
migrating onto `_shared/`, `dd-coreweave-integration` is 233 lines of
`SKILL.md` and 412 lines of its own `setup.py`. Check before adding.
