# Putting index.babelcue.com on its server

To run an index of your own, [the docs](https://docs.babelcue.com/run-your-own-index/) are the better start.

One small server runs three containers: Caddy (HTTPS), the website, and PostgreSQL.

## 1. Accounts and keys

- **Server:** a DigitalOcean droplet with Ubuntu 26.04, 1 GB of memory and your SSH key. In
  DigitalOcean's firewall, allow only ports 22, 80 and 443 (TCP) from outside.
- **Address:** at Namecheap, add an `A` record for `index` with the droplet's IP address.
- **Backups:** at Backblaze B2, make a private bucket and an application key that is **write only** and
  works for this bucket only. In the bucket's lifecycle settings, hide files after 29 days and delete
  them a day later.
- **Backup key:** on your own computer, install [age](https://age-encryption.org) and run
  `age-keygen -o index-backup-key.txt`. Keep this file in two safe places and never on the server.
  Without it, no backup can be opened. The server gets only the public key that is printed.

## 2. The server

As root, on the server:

```sh
apt update && apt full-upgrade -y
apt install -y docker.io docker-compose-v2 age git unattended-upgrades
fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
echo '/swapfile none swap sw 0 0' >> /etc/fstab
systemctl enable --now docker

git clone https://github.com/joe-eklund/babelcue-index /opt/babelcue-index
cd /opt/babelcue-index
cp .env.example .env && chmod 600 .env
nano .env                 # SITE_URL=https://index.babelcue.com, CONTACT=contact@babelcue.com, SHOW_BACKUPS=true, and the rest
docker compose up -d
docker compose exec app python -m app.cli import-sheet
docker compose exec app python -m app.cli setup-link    # opens the admin area for you
```

## 3. Nightly backups

```sh
cp deploy/babelcue-index-backup.* /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now babelcue-index-backup.timer
systemctl start babelcue-index-backup && journalctl -u babelcue-index-backup -n 5
```

The admin page shows when the last backup was saved. **Test a restore before you rely on it.**

## Update

```sh
cd /opt/babelcue-index && git pull && docker compose pull && docker compose up -d
```

## Restore a backup

Download the backup from Backblaze's website. On your own computer, open it and send it to the server.
This replaces everything on the server:

```sh
age -d -i index-backup-key.txt index-….dump.age | ssh root@SERVER /opt/babelcue-index/deploy/restore.sh --replace-everything
```
