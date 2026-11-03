# Deploying options-desk (Ubuntu droplet)

Run these as the owner (a sudo-capable user). Never paste API keys or tokens into chat or tickets;
type them into the `.env` file on the server yourself.

## 0. Prerequisites

- This bot needs its OWN Alpaca paper account (separate from the one TradeWise uses), so positions
  and orders never mix. Generate paper keys for that account.
- The GitHub repo `sre253/options-desk` must be created by the owner and this code pushed to it first.
- Python 3.11 or newer is required. Check:

  ```
  python3 --version
  ```

  If it is older than 3.11, install 3.12 from deadsnakes:

  ```
  sudo add-apt-repository ppa:deadsnakes/ppa
  sudo apt update
  sudo apt install python3.12 python3.12-venv
  ```

  and use `python3.12` instead of `python3` in step 3.

## 1. Create the service user (no login shell)

```
sudo useradd --system --create-home --shell /usr/sbin/nologin optionsdesk
```

## 2. Clone the repo

```
sudo git clone git@github.com:sre253/options-desk.git /opt/options-desk
sudo chown -R optionsdesk:optionsdesk /opt/options-desk
```

The clone runs as root via sudo, so root needs a GitHub SSH key (a read-only deploy key is enough).
Allow root to run git in the service-owned directory:

```
sudo git config --global --add safe.directory /opt/options-desk
```

## 3. Create the virtualenv and install

```
sudo -u optionsdesk python3 -m venv /opt/options-desk/venv
sudo -u optionsdesk /opt/options-desk/venv/bin/pip install --upgrade pip
sudo -u optionsdesk /opt/options-desk/venv/bin/pip install /opt/options-desk
```

(Equivalent to `pip install .` from inside `/opt/options-desk`.)

## 4. Create `.env` and the data directory

```
sudo -u optionsdesk mkdir -p /opt/options-desk/data
sudo -u optionsdesk cp /opt/options-desk/.env.example /opt/options-desk/.env
sudo chown optionsdesk:optionsdesk /opt/options-desk/.env
sudo chmod 600 /opt/options-desk/.env
sudo -u optionsdesk nano /opt/options-desk/.env
```

Replace every `PASTE_..._HERE` placeholder with your real values. Make sure these are set:

```
ALPACA_TRADING_URL=https://paper-api.alpaca.markets
DB_PATH=/opt/options-desk/data/desk.db
```

## 5. Smoke test (read-only, as the service user, before enabling)

```
cd /opt/options-desk
sudo -u optionsdesk /opt/options-desk/venv/bin/python scripts/smoke.py
sudo -u optionsdesk /opt/options-desk/venv/bin/python scripts/smoke.py --send-test-alert
```

The first command prints, per underlying, the chain size and either a would-be idea or a skip reason.
It never places or cancels orders and works outside market hours (it reports `market open: False`).
The second also sends "options-desk test alert" to Telegram; confirm it arrives.

## 6. Install and start the service

```
sudo cp /opt/options-desk/deploy/options-desk.service /etc/systemd/system/options-desk.service
sudo systemctl daemon-reload
sudo systemctl enable --now options-desk
systemctl status options-desk
```

## 7. Logs

```
journalctl -u options-desk -f
```

## Changing configuration

`.env` is read once at startup. After changing ANY value (including `KILL_SWITCH_RESET=1` to clear
the kill switch), run:

```
sudo systemctl restart options-desk
```

Set `KILL_SWITCH_RESET` back to `false` after the reset takes effect if you want the switch re-armed.

## Updating

```
sudo git -C /opt/options-desk pull
sudo chown -R optionsdesk:optionsdesk /opt/options-desk
sudo -u optionsdesk /opt/options-desk/venv/bin/pip install /opt/options-desk
sudo systemctl restart options-desk
```
