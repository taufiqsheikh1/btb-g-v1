# VPS restore runbook

The bot was paused and removed from the VPS on 2026-11-25 to host another project.
The code lives in this repository; the live state and secrets are in the local backup
zip (not committed).

## What you need

- This repository (branch `dsh-agent` or the last live tag `vps-final-2026-11-06`).
- The backup zip created at teardown (`btb-vps-backup-2026-11-25.zip`). It contains
  `config.py`, the dsh credentials, the agent state/logs, the service files and the
  GitHub deploy key. Treat it as a secret.
- The Bybit and OpenRouter API keys were **not** revoked; they are in the backup.
- A clean Ubuntu VPS with root access.

## Restore

1. Install base tools:
   - `apt-get update && apt-get install -y python3 python3-venv git curl`
2. Clone and check out the last live tag:
   - `git clone <repo> /opt/btb-g`
   - `cd /opt/btb-g && git checkout vps-final-2026-11-06`
3. Create the runtime user and venv:
   - `useradd -m -s /bin/bash botuser`
   - `python3 -m venv /opt/btb-g/venv`
   - `/opt/btb-g/venv/bin/pip install -r requirements.txt`
4. Restore secrets from the zip (never commit them):
   - `config.py` → `/opt/btb-g/config.py`, mode 600, owner botuser
   - `home/botuser/.ssh/` → `/home/botuser/.ssh/`, mode 700/600, owner botuser
   - `/opt/btb-agent/` → same path, mode 700, owner botuser
   - service files → `/etc/systemd/system/`
5. Install the dsh runtime if using the agent:
   - Node 22 + npm, then the pinned `@deepseek-ai/dsh` version used before
   - `DSH_HOME=/opt/btb-agent`
   - restore the headless profile patch and `.credentials.yaml` from the zip
6. Recreate the swap file if desired (2 GB) and add it to `/etc/fstab`.
7. Enable the service:
   - `systemctl daemon-reload`
   - `systemctl enable --now btb-looper`
8. Verify:
   - `systemctl is-active btb-looper`
   - flat, 0 open orders, wallet unchanged
   - run a short dry-run before enabling live entries

## Notes

- The old API keys are still valid. If they were rotated in the meantime, replace them
  in `config.py` and the dsh credentials.
- The GitHub deploy key is in the backup; re-add it if the repository remote needs it.
- Do not commit `config.py`, the zip, the dsh credentials, or `AGENTS.md`.
- The redesign for the next version is in `docs/redesign-v2.md`.
