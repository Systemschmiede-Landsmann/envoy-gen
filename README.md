# envoy-gen

Generates the configuration for an [Envoy](https://www.envoyproxy.io/) reverse proxy that runs as a systemd service in front of a Kubernetes cluster, and manages its TLS certificates — issued by [Let's Encrypt](https://letsencrypt.org/) or provided as ready-made files.

Everything is driven by one host-specific `config.yaml`. All scripts read it, so hostnames, certificates and upstreams are changed in one place instead of editing `envoy.yaml` by hand.

## Contents

- [How it works](#how-it-works)
- [Repository layout](#repository-layout)
- [Requirements](#requirements)
- [Installation](#installation)
- [Configuration](#configuration)
- [First deployment](#first-deployment)
- [Scripts](#scripts)
- [Certificates](#certificates)
- [Keycloak (Open-Xchange login)](#keycloak-open-xchange-login)
- [Day-to-day operations](#day-to-day-operations)
- [Troubleshooting](#troubleshooting)
- [Known limitations](#known-limitations)

## How it works

```
Internet
   │
   ▼
Firewall / router (NAT 80 + 443)
   │
   ▼
Envoy (systemd service, Debian/Ubuntu host)
   ├── :80   /.well-known/acme-challenge/  ──►  127.0.0.1:<acme_port>  (certbot webroot server)
   │         everything else               ──►  301 redirect to HTTPS
   └── :443  TLS termination, one filter chain per host (SNI)
             │
             ├──►  Kubernetes NodePort (e.g. Istio ingress gateway, 30080)
             └──►  Keycloak NodePort (optional, 31537)
```

Envoy runs **outside** the cluster. It terminates TLS and forwards plain HTTP/1.1 to the NodePort upstream. Let's Encrypt certificates are issued with certbot in webroot mode (HTTP-01): Envoy forwards the challenge path to a small local web server, so issuance and renewal work while Envoy keeps serving traffic.

## Repository layout

```
envoy-gen/
├── config.example.yaml          # documented example — copy to config.yaml
├── config.yaml                  # host-specific configuration (not in git)
├── install_envoy.py             # installs Envoy via apt and sets up the systemd unit
├── generate.py                  # renders envoy.yaml from config.yaml + templates
├── acme.py                      # issues, deploys and renews Let's Encrypt certificates
├── preflight.py                 # checks all requirements and reports PASS/WARN/FAIL
├── common.py                    # shared helpers (host selection, cert paths, checks)
└── templates/
    ├── envoy.yaml.j2            # full config (HTTP + TLS)
    └── envoy.bootstrap.yaml.j2  # bootstrap config (HTTP only, no certificates needed)
```

## Requirements

- Debian or Ubuntu
- Python 3.10+ with `jinja2` and `pyyaml`
- `openssl` (certificate verification)
- `certbot` (only if Let's Encrypt is used)
- Envoy — installed by `install_envoy.py` or already present
- Public DNS records pointing to this host for every Let's Encrypt domain, ports 80 and 443 reachable from the internet

```bash
sudo apt install python3 python3-jinja2 python3-yaml openssl certbot
```

## Installation

### 1. Get the scripts

```bash
sudo git clone https://github.com/Systemschmiede-Landsmann/envoy-gen.git /opt/envoy-gen
cd /opt/envoy-gen
```

### 2. Create the configuration

`config.yaml` is host-specific and listed in `.gitignore`, so `git pull` never overwrites it.

```bash
sudo cp config.example.yaml config.yaml
sudo nano config.yaml
```

### 3. Install Envoy

`install_envoy.py` installs Envoy from the official apt repository and creates a systemd unit that starts Envoy with `envoy.config_output` from `config.yaml`.

```bash
sudo python3 install_envoy.py --dry-run   # show what would be done
sudo python3 install_envoy.py
```

| Step | Result |
|---|---|
| Repository key | `/etc/apt/keyrings/envoy-keyring.gpg` |
| Repository | `/etc/apt/sources.list.d/envoy.list` (codename from `/etc/os-release`) |
| Package | `apt-get install envoy` |
| systemd unit | `/etc/systemd/system/envoy.service` — only written if no unit exists |
| Service | enabled; started only if the Envoy config file already exists |

| Option | Effect |
|---|---|
| `--dry-run` | Print all actions, change nothing |
| `--force-unit` | Replace an existing unit; the old one is kept as `envoy.service.bak-<timestamp>` |
| `--no-unit` | Install the package only, leave the systemd unit alone |

If your release is not yet published in the Envoy repository, use a compatible codename:

```yaml
envoy:
  install:
    apt_codename: bookworm
```

Skip this step if Envoy is already installed. `preflight.py` finds the binary and reports its version.

#### Migrating from a downloaded binary

Hosts set up by an Open-Xchange deployment usually run a downloaded binary (for example `/usr/local/bin/envoy`) with a unit created by that deployment. To switch to the apt package:

```bash
systemctl cat envoy                              # note any extra start options
sudo python3 install_envoy.py --force-unit
sudo systemctl status envoy
sudo python3 preflight.py --skip-dns
```

Copy extra start options from the backed-up unit (log path, concurrency, …) into the new unit if you need them, then remove the old binary.

## Configuration

`config.example.yaml` documents every option. The sections:

### `envoy`

```yaml
envoy:
  log_dir: /var/log/envoy
  service_user: root
  config_output: /usr/local/etc/envoy/envoy.yaml
  restart_command: restart
  # binary: /usr/local/bin/envoy
  # install:
  #   apt_codename: bookworm
  upstream:
    address: 10.0.0.1
    port: 30080
  http_protocol_options:
    accept_http_10: true
    default_host_for_http_10: "localhost"
```

| Key | Description |
|---|---|
| `log_dir` | Created by `generate.py` together with `access.log` and `access_http.log`, owned by `service_user` |
| `service_user` | User Envoy runs as (`systemctl show envoy --property=User`; an empty `User=` means `root`) |
| `config_output` | Where `generate.py` writes `envoy.yaml` (overridable with `--output`) |
| `restart_command` | `restart` (default) or `reload` — Envoy units usually have no `ExecReload` |
| `binary` | Optional. Without it the binary is searched in `PATH`, `/usr/local/bin`, `/usr/bin`, `/usr/sbin`, `/opt/envoy/bin`, `/opt/envoy`, then `ExecStart` of `envoy.service` |
| `install.apt_codename` | Optional codename override for `install_envoy.py` |
| `upstream` | NodePort upstream for all hosts |
| `http_protocol_options` | Optional. Needed when a proxy in front of Envoy sends HTTP/1.0 — see [Troubleshooting](#troubleshooting). Remove the block if not needed. |

### `letsencrypt`

```yaml
letsencrypt:
  enabled: true
  acme_port: 8888
  email: admin@example.com
  webroot_dir: /var/www
  staging: false
  all_hosts: true
```

| Key | Description |
|---|---|
| `enabled` | Master switch. `false` disables everything ACME-related; the section may then be omitted |
| `acme_port` | Local port of the webroot server that answers the HTTP-01 challenge |
| `email` | Let's Encrypt account address |
| `webroot_dir` | Parent directory of `.well-known/` — certbot creates the subdirectory itself |
| `staging` | `true` uses the Let's Encrypt staging server (untrusted certificates, no rate limits) |
| `all_hosts` | `true`: every enabled host uses Let's Encrypt. `false`: only hosts with `letsencrypt: true` |

### `certificates`

```yaml
certificates:
  mode: per_host
  cert_dir: /usr/local/etc/envoy
  # shared:
  #   fullchain: shared-tls.fullchain.pem
  #   privkey:   shared-tls.privkey.pem
```

| Key | Description |
|---|---|
| `mode` | `per_host`: each host has its own `cert` block. `shared`: one certificate for all hosts (`certificates.shared`) |
| `cert_dir` | Base directory for relative file names. Absolute paths are used as they are |

### `hosts`

```yaml
hosts:
  - name: main
    domains:
      - ox.example.com
      - dav.ox.example.com
    enabled: true
    letsencrypt: true
    cert:
      fullchain: main-tls.fullchain.pem
      privkey:   main-tls.privkey.pem
```

Each enabled host becomes one TLS filter chain matching its `domains` via SNI. `enabled: false` removes the host from the generated config. `letsencrypt` only matters when `all_hosts: false`. `cert` is required in `per_host` mode. The name `keycloak` is reserved.

### `keycloak`

Optional — see [Keycloak](#keycloak-open-xchange-login).

## First deployment

### With Let's Encrypt

Envoy cannot start a TLS listener before the certificate files exist. The bootstrap config serves only port 80 (ACME challenge, no redirect) until the first certificates are issued:

```bash
sudo python3 generate.py --bootstrap --reload   # HTTP only
sudo python3 preflight.py                       # everything PASS?
sudo python3 acme.py --staging                  # test run against staging
sudo python3 acme.py --production               # real certificates, copied to cert_dir
sudo python3 acme.py --install-hook             # automatic renewal
sudo python3 generate.py --reload               # full config with TLS
```

### With provided certificates only

No bootstrap needed. Copy the files to the configured locations, then:

```bash
sudo python3 preflight.py --skip-dns
sudo python3 generate.py --reload
```

## Scripts

All scripts accept `--config <path>` (default: `config.yaml` next to the script) and need root for anything that writes system files.

### `install_envoy.py`

See [Install Envoy](#3-install-envoy).

### `generate.py`

Renders `envoy.yaml`, creates the log directory and optionally validates and applies the result.

| Option | Effect |
|---|---|
| *(none)* | Full config (HTTP + TLS) |
| `--bootstrap` | HTTP-only config, no certificates required |
| `--dry-run` | Print the config, write nothing |
| `--validate` | Run `envoy --mode validate` on the written file |
| `--reload` | Validate, then `systemctl <restart_command> envoy` |
| `--skip-cert-check` | Write the full config even if the certificate check fails |
| `--no-logdir` | Do not create or chown the log directory |
| `--output <path>` | Override `envoy.config_output` |
| `--templates <dir>` | Use another template directory |

Before writing a full config, every certificate is verified (see [Certificate verification](#certificate-verification)); errors abort the run and nothing is written. `--validate` and `--reload` need the Envoy binary — if it is missing, the run aborts before `envoy.yaml` is written.

### `acme.py`

Issues Let's Encrypt certificates with `certbot certonly --webroot`, copies them from `/etc/letsencrypt/live/<first domain>/` to the paths configured for each host, and restarts Envoy. Only hosts selected for Let's Encrypt are touched; if there are none, the script exits with a message.

| Option | Effect |
|---|---|
| *(none)* | Issue/renew; server from `letsencrypt.staging` |
| `--staging` / `--production` | Override `letsencrypt.staging` |
| `--expand` | Add new domains to an existing certificate |
| `--force-renewal` | Renew even if the certificate is not yet due |
| `--install-hook` | Install the certbot renewal hooks (below) |
| `--deploy-only` | Copy certificates and restart Envoy, do not run certbot (used by the deploy hook) |
| `--dry-run` | certbot dry run, no files copied |
| `--no-reload` | Do not restart Envoy |
| `--no-webroot-server` | Do not start the built-in webroot server (if another server already serves `webroot_dir`) |

In staging mode certificates are issued but never copied to `cert_dir` and Envoy is not restarted. A later `--production` run detects the staging certificate (via `/etc/letsencrypt/renewal/<domain>.conf` or the certificate issuer) and replaces it with `--force-renewal`. A staging certificate is never deployed to Envoy — neither by `acme.py` nor by the deploy hook.

**Renewal hooks** (`--install-hook`):

| Hook | File | Purpose |
|---|---|---|
| pre | `/etc/letsencrypt/renewal-hooks/pre/start-webroot.sh` | Starts the webroot server on `acme_port` |
| post | `/etc/letsencrypt/renewal-hooks/post/stop-webroot.sh` | Stops it again |
| deploy | `/etc/letsencrypt/renewal-hooks/deploy/envoy-deploy.sh` | Runs `acme.py --deploy-only` |

Renewals then run automatically via `certbot.timer`. Test with `sudo certbot renew --dry-run`.

### `preflight.py`

Checks everything needed before deploying or issuing certificates and ends with a summary (exit code 1 if anything failed).

```bash
sudo python3 preflight.py
sudo python3 preflight.py --skip-dns   # skip DNS and port 80 reachability checks
```

| Area | Checks |
|---|---|
| Tools | `python3`, `systemctl`, `ss`, `openssl`, `certbot` (if Let's Encrypt is used), Python modules |
| Config | Required fields, certificate mode; Keycloak upstream is reported |
| Envoy | Binary found, version, same binary as `ExecStart` of the unit; unit exists and is active |
| Ports | 80 and 443 listening (443 only a warning during the bootstrap phase) |
| Directories | `log_dir`, `cert_dir` and (with Let's Encrypt) `webroot_dir` writable |
| Certificates | Same checks as `generate.py` |
| Let's Encrypt | certbot version, renewal hooks, DNS of every domain points to this host, challenge path reachable |

## Certificates

Each enabled host gets its certificate from one of two sources:

- **Let's Encrypt** — issued and renewed by `acme.py`
- **Provided** — files you supply (internal CA, commercial certificate, …)

Selection:

| `letsencrypt.enabled` | `letsencrypt.all_hosts` | Hosts using Let's Encrypt |
|---|---|---|
| `false` (or section missing) | — | none |
| `true` | `true` | all enabled hosts |
| `true` | `false` | hosts with `letsencrypt: true` |

All other hosts use the files from their `cert` block (or `certificates.shared`). `acme.py` never modifies them. The ACME route is only added to the Envoy config when at least one host uses Let's Encrypt.

### Provided certificates

```yaml
letsencrypt:
  enabled: false

certificates:
  mode: per_host
  cert_dir: /usr/local/etc/envoy

hosts:
  - name: main
    domains: [example.com, dav.example.com]
    cert:
      fullchain: main.fullchain.pem             # relative -> cert_dir
      privkey:   /etc/ssl/private/main.key      # absolute path used as is
```

`fullchain` must contain the server certificate first, followed by the intermediate certificates.

### Mixing both sources

```yaml
letsencrypt:
  enabled: true
  all_hosts: false

hosts:
  - name: main
    letsencrypt: true              # issued by acme.py
    ...
  - name: legacy
    letsencrypt: false             # provided files
    cert:
      fullchain: legacy.fullchain.pem
      privkey:   legacy.key
```

### Certificate verification

`generate.py` (full mode) and `preflight.py` check every certificate/key pair with `openssl`:

| Check | Result |
|---|---|
| Files exist and are readable | error |
| Private key matches the certificate | error |
| Certificate not expired | error |
| Expires within 14 days | warning |
| Every domain of the host covered by the certificate SANs (wildcards supported) | warning |

`--skip-cert-check` writes the config anyway, e.g. before the files have been copied.

## Keycloak (Open-Xchange login)

If Keycloak is deployed together with Open-Xchange, it listens on its own NodePort (default `31537`; Open-Xchange stays on `30080`) under its own hostname.

```yaml
keycloak:
  enabled: true
  domains:
    - keycloak.example.com
  upstream:
    # address: 10.0.0.1        # default: envoy.upstream.address
    port: 31537
  letsencrypt: true            # only relevant when all_hosts is false
  cert:                        # only for mode: per_host
    fullchain: keycloak-tls.fullchain.pem
    privkey:   keycloak-tls.privkey.pem
```

Keycloak is then handled like an additional host: its own filter chain (SNI on `keycloak.domains`), its own cluster `keycloak-http`, its own certificate (or the shared one, which must then cover the Keycloak hostname), and it takes part in the Let's Encrypt selection, DNS checks and certificate checks. With `enabled: false` (default) nothing Keycloak-related is generated. Envoy talks plain HTTP to the Keycloak upstream.

## Day-to-day operations

### Update envoy-gen and Envoy

```bash
cd /opt/envoy-gen
sudo git pull
diff config.example.yaml config.yaml     # new options?
sudo python3 acme.py --install-hook      # refresh renewal hooks (Let's Encrypt only)
sudo python3 generate.py --reload

sudo apt update && sudo apt upgrade      # Envoy from apt.envoyproxy.io
sudo systemctl restart envoy             # running Envoy keeps the old binary until restarted
```

### Add a domain

```bash
sudo nano config.yaml                    # add the domain to the host
sudo python3 acme.py --expand            # Let's Encrypt hosts only
sudo python3 generate.py --reload
```

For provided certificates, replace the files first so the new domain is covered.

### Add a host

Add a `hosts` entry, then `sudo python3 acme.py` (Let's Encrypt) or copy its files (provided), then `sudo python3 generate.py --reload`.

### Force a renewal

```bash
sudo python3 acme.py --force-renewal
```

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| certbot: `Connection refused` / timeout | Envoy not running on port 80 (bootstrap config not applied), NAT/firewall, or DNS not pointing to this host — run `preflight.py` |
| certbot: `404` on the challenge | `webroot_dir` must be the **parent** of `.well-known/` (e.g. `/var/www`) |
| HTTP `426 Upgrade Required` | A proxy in front of Envoy sends HTTP/1.0 (often with `Upgrade-Insecure-Requests`). Set `envoy.http_protocol_options`; the header is then removed as well |
| Challenge blocked by a WAF (e.g. OPNsense) | Allow `/.well-known/acme-challenge/` |
| `systemctl reload envoy` not supported | Use `restart_command: restart` |
| `chown: invalid user` | `service_user` does not exist — check `systemctl show envoy --property=User` |
| `certbot not found` under sudo | certbot is not in root's `PATH` — install it via apt or link it to `/usr/bin` |
| `Another instance of Certbot is already running` in hooks | Old hooks — run `acme.py --install-hook` again |
| `envoy binary not found` | Run `install_envoy.py` or set `envoy.binary` |
| curl error 16 / HTTP/2 errors against the upstream | ALPN is fixed to `http/1.1` in `templates/envoy.yaml.j2`; keep it unless the upstream speaks HTTP/2 |

## Known limitations

- **Certificate lineage name:** `acme.py` expects the certificate in `/etc/letsencrypt/live/<first domain of the host>/`. If certbot created a lineage with a suffix (`<domain>-0001`), delete the old lineage or rename it accordingly.
- **Upstream protocol:** Envoy always speaks plain HTTP/1.1 to the upstreams.
- **`install_envoy.py`** supports Debian/Ubuntu only. Whether the apt package ships its own systemd unit is detected at install time; the unit in `/etc/systemd/system` takes precedence.

## License

MIT
