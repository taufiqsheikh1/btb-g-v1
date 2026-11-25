# VPS teardown — 2026-11-25

The bot was paused on 2026-11-06 and the VPS was cleaned on 2026-11-25 so another
project can use it for about a month.

## State at teardown

- Service: inactive and disabled.
- Positions: none. Open orders: none.
- Wallet: 7.17 USDT (unchanged by the teardown).
- Last deployed commit: `1444f3b` (tag `vps-final-2026-11-06`), branch `dsh-agent`.
- No unpushed commits on the VPS. `prod` and `main` are already on GitHub.

## Removed

- `btb-looper` service and drop-in.
- `/opt/btb-g` (code, venv, logs) and `/opt/btb-agent` (dsh home, credentials, sessions).
- `botuser` and its home (including the GitHub deploy key).
- The `btb` shim.
- Node 22, npm, pnpm, corepack, dsh, the NodeSource repository, and the npm cache.
- The 2 GB swap file and its fstab entry.
- Shell history, journal entries, and temporary files.

## Backup

Local only: `backups/btb-vps-backup-2026-11-25.zip` (gitignored). It contains the
live `config.py`, dsh credentials, agent state/logs, service files, and deploy key.
It is a secret; do not share or commit it.

## Keys

The Bybit and OpenRouter keys were **not** revoked. They are in the backup and can be
reused. The VPS no longer holds them.

## Restore

See `docs/vps-restore.md`. The next design is in `docs/redesign-v2.md`.
