# CLAUDE.md

Scout Manager: a custom Frappe/ERPNext v16 app for troop 188e Montréal-Nord (supplier invoice intake, Desjardins transaction import and bank reconciliation).

## Pushing to `main` deploys to production

The production image is built in `erpnext-docker`, which clones this repo's `main` on every build (each Monday, and on each push to its `v16` branch). The server picks up the new image daily and runs `bench migrate`. Test first, and ask mag before pushing to `main`.

## Dev environment

Run from the host:

```bash
./dev.sh up        # start the stack (first run builds the bench: several minutes)
./dev.sh test      # all scout_manager tests
./dev.sh test --module scout_manager.scout_manager.invoice_intake.test_invoice_intake
./dev.sh migrate
./dev.sh bench list-apps
```

`./dev.sh help` lists the rest. Reuse this stack for ERPNext's tests too. They run on their own site, created on first use:

```bash
./dev.sh erpnext-test    # the fork's banking tests; pass --module to pick others
```

- `./dev.sh test` writes to the database of the dev site, `development.localhost`.
- `migrate` rewrites exported files such as the sidebar JSON (developer mode). Revert a diff that only changes `modified`.
- The bench is in `development/frappe-bench` (gitignored, several GB): scope searches to `scout_manager/`.

## Related repositories (siblings of this one)

| Repo | Role |
|---|---|
| `../erpnext-docker` | Builds the production image; its `apps.json` lists the app branches |
| `../erpnext` | Clone of the fork `marcag3/erpnext`, used to rebase its one banking patch. Fetch first: it lags behind `origin`. The dev bench has its own clone in `development/frappe-bench/apps/erpnext` |
| `../comptabilite-188` | Procedures for accounting work on the live site |

`.devcontainer/apps.json` mirrors `../erpnext-docker/apps.json`, minus `scout_manager` (linked from this checkout): change them together.

## Production data

Dumps of the production database hold personal and financial data and live outside the repo, in `~/erpnext-dumps/`. Ask mag before reading or restoring one. Before a restore, keep the dev site from acting on real data:

```bash
./dev.sh bench set-config -p pause_scheduler 1
./dev.sh bench set-config -p mute_emails 1
```
