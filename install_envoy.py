#!/usr/bin/env python3
"""
Envoy Installer
Installs envoy from the official apt repository (apt.envoyproxy.io) and
sets up a systemd unit that uses envoy.config_output from config.yaml.

Steps:
  1. Install prerequisites (ca-certificates, curl, gnupg)
  2. Install the repository signing key  -> /etc/apt/keyrings/envoy-keyring.gpg
  3. Add the repository                  -> /etc/apt/sources.list.d/envoy.list
  4. apt-get update && apt-get install envoy
  5. Write /etc/systemd/system/envoy.service (only if no unit exists, or --force-unit)
  6. Enable the service (start it only if the envoy config already exists)

Afterwards envoy is updated with the normal system updates:
  apt update && apt upgrade && systemctl restart envoy

Usage:
  sudo python3 install_envoy.py --dry-run     # show what would be done
  sudo python3 install_envoy.py
  sudo python3 install_envoy.py --force-unit  # replace an existing unit (backup is kept)
"""

import os
import sys
import shutil
import argparse
import subprocess
from datetime import datetime

import yaml

from common import missing_config_hint, find_envoy_binary, get_envoy_version, get_unit_envoy_binary


SCRIPT_DIR     = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.join(SCRIPT_DIR, 'config.yaml')

REPO_URL     = 'https://apt.envoyproxy.io'
KEY_URL      = 'https://apt.envoyproxy.io/signing.key'
KEYRING      = '/etc/apt/keyrings/envoy-keyring.gpg'
SOURCES_LIST = '/etc/apt/sources.list.d/envoy.list'
UNIT_PATH    = '/etc/systemd/system/envoy.service'

# Codenames listed in the envoy install docs
SUPPORTED_CODENAMES = ['bullseye', 'bookworm', 'trixie', 'focal', 'jammy', 'noble']

# Used when the repository has no suite for the detected codename yet
CODENAME_FALLBACK = {
    'trixie': 'bookworm',
    'noble':  'jammy',
}

DEFAULT_CONFIG_OUTPUT = '/etc/envoy/envoy.yaml'

DRY_RUN = False


# ============================================================
# Helpers
# ============================================================

def info(msg: str) -> None:
    print(f"[+] {msg}")


def warn(msg: str) -> None:
    print(f"[~] {msg}")


def die(msg: str) -> None:
    print(f"[ERROR] {msg}", file=sys.stderr)
    sys.exit(1)


def run(cmd: list, check: bool = True, **kwargs) -> subprocess.CompletedProcess | None:
    """Run a command, or only print it in dry-run mode."""
    if DRY_RUN:
        print(f"    (dry-run) {' '.join(cmd)}")
        return None
    print(f"    $ {' '.join(cmd)}")
    try:
        return subprocess.run(cmd, check=check, **kwargs)
    except subprocess.CalledProcessError as e:
        die(f"command failed ({e.returncode}): {' '.join(cmd)}")
    except FileNotFoundError:
        die(f"command not found: {cmd[0]}")


def write_file(path: str, content: str, mode: int = 0o644) -> None:
    if DRY_RUN:
        print(f"    (dry-run) write {path}:")
        for line in content.rstrip().splitlines():
            print(f"      {line}")
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(content)
    os.chmod(path, mode)
    print(f"    wrote {path}")


def load_config(path: str) -> dict:
    if not os.path.isfile(path):
        die(f"config not found: {path}\n        {missing_config_hint(path)}")
    with open(path) as f:
        return yaml.safe_load(f) or {}


def read_os_release() -> dict:
    data = {}
    try:
        with open('/etc/os-release') as f:
            for line in f:
                if '=' in line:
                    k, v = line.rstrip().split('=', 1)
                    data[k] = v.strip('"')
    except OSError:
        pass
    return data


# ============================================================
# Steps
# ============================================================

def resolve_codename(cfg: dict) -> str:
    """Codename for the apt source: envoy.install.apt_codename > /etc/os-release."""
    override = ((cfg.get('envoy') or {}).get('install') or {}).get('apt_codename')
    if override:
        info(f"Using apt codename from config: {override}")
        return override

    osr = read_os_release()
    if osr.get('ID') not in ('debian', 'ubuntu') and 'debian' not in osr.get('ID_LIKE', ''):
        die(f"unsupported distribution: {osr.get('PRETTY_NAME', 'unknown')} — only Debian/Ubuntu are supported")
    codename = osr.get('VERSION_CODENAME')
    if not codename:
        die("cannot detect the distribution codename — set envoy.install.apt_codename in config.yaml")
    if codename not in SUPPORTED_CODENAMES:
        die(f"codename '{codename}' is not in the list of supported codenames "
            f"({', '.join(SUPPORTED_CODENAMES)}). "
            "Set envoy.install.apt_codename in config.yaml (e.g. bookworm) to use a compatible repository.")
    info(f"Detected {osr.get('PRETTY_NAME', codename)} — codename: {codename}")

    if repo_has_suite(codename) is False:
        fallback = CODENAME_FALLBACK.get(codename)
        if fallback and repo_has_suite(fallback) is not False:
            warn(f"{REPO_URL} has no '{codename}' suite yet — using '{fallback}' instead")
            warn(f"Set envoy.install.apt_codename in config.yaml to override")
            return fallback
        die(f"{REPO_URL} has no '{codename}' suite — "
            "set envoy.install.apt_codename in config.yaml to a compatible codename")
    return codename


def repo_has_suite(codename: str) -> bool | None:
    """True/False if dists/<codename>/Release exists, None if it could not be checked."""
    if not shutil.which('curl'):
        return None
    result = subprocess.run(
        ['curl', '-sS', '-o', '/dev/null', '-w', '%{http_code}', '-m', '15',
         f"{REPO_URL}/dists/{codename}/Release"],
        capture_output=True, text=True
    )
    code = result.stdout.strip()
    if code == '200':
        return True
    if code == '404':
        return False
    return None


def install_prerequisites() -> None:
    missing = [p for p, b in (('curl', 'curl'), ('gnupg', 'gpg')) if not shutil.which(b)]
    if not os.path.isdir('/etc/ssl/certs') or not os.listdir('/etc/ssl/certs'):
        missing.append('ca-certificates')
    if not missing:
        info("Prerequisites present (curl, gnupg, ca-certificates)")
        return
    info(f"Installing prerequisites: {' '.join(missing)}")
    run(['apt-get', 'update'])
    run(['apt-get', 'install', '-y', *missing])


def install_repo_key() -> None:
    info(f"Installing repository key -> {KEYRING}")
    if DRY_RUN:
        print(f"    (dry-run) curl -fsSL {KEY_URL} | gpg --dearmor -o {KEYRING}")
        return
    os.makedirs(os.path.dirname(KEYRING), mode=0o755, exist_ok=True)
    key = subprocess.run(['curl', '-fsSL', KEY_URL], capture_output=True)
    if key.returncode != 0 or not key.stdout:
        die(f"could not download {KEY_URL}: {key.stderr.decode().strip()}")
    gpg = subprocess.run(['gpg', '--batch', '--yes', '--dearmor', '-o', KEYRING],
                         input=key.stdout, capture_output=True)
    if gpg.returncode != 0:
        die(f"gpg --dearmor failed: {gpg.stderr.decode().strip()}")
    os.chmod(KEYRING, 0o644)


def install_repo_source(codename: str) -> None:
    arch = 'amd64'
    if shutil.which('dpkg'):
        arch = subprocess.run(['dpkg', '--print-architecture'], capture_output=True, text=True).stdout.strip() or arch
    line = f"deb [arch={arch} signed-by={KEYRING}] {REPO_URL} {codename} main\n"
    info(f"Adding repository -> {SOURCES_LIST}")
    write_file(SOURCES_LIST, line)


def install_package() -> None:
    info("Installing envoy package")
    if DRY_RUN:
        run(['apt-get', 'update'])
        run(['apt-get', 'install', '-y', 'envoy'])
        return
    print("    $ apt-get update")
    if subprocess.run(['apt-get', 'update']).returncode != 0:
        # a broken source would block every later apt-get update on this host
        if os.path.isfile(SOURCES_LIST):
            os.remove(SOURCES_LIST)
            warn(f"Removed {SOURCES_LIST} again so apt keeps working")
        die("apt-get update failed — see output above")
    run(['apt-get', 'install', '-y', 'envoy'])


def package_binary() -> str | None:
    """Return the envoy binary installed by the package (dpkg -L)."""
    result = subprocess.run(['dpkg', '-L', 'envoy'], capture_output=True, text=True)
    for line in result.stdout.splitlines():
        if line.endswith('/bin/envoy') and os.path.isfile(line):
            return line
    return None


def package_unit() -> str | None:
    """Return a systemd unit shipped by the package, if any."""
    result = subprocess.run(['dpkg', '-L', 'envoy'], capture_output=True, text=True)
    for line in result.stdout.splitlines():
        if line.endswith('/envoy.service'):
            return line
    return None


def render_unit(binary: str, cfg: dict) -> str:
    envoy_cfg   = cfg.get('envoy') or {}
    user        = envoy_cfg.get('service_user', 'root')
    config_path = envoy_cfg.get('config_output', DEFAULT_CONFIG_OUTPUT)
    caps = ''
    if user != 'root':
        caps = ("AmbientCapabilities=CAP_NET_BIND_SERVICE\n"
                "CapabilityBoundingSet=CAP_NET_BIND_SERVICE\n")
    return f"""# managed by envoy-gen install_envoy.py
[Unit]
Description=Envoy Proxy
Documentation=https://www.envoyproxy.io/docs
After=network-online.target
Wants=network-online.target

[Service]
User={user}
ExecStart={binary} -c {config_path}
Restart=on-failure
RestartSec=5
LimitNOFILE=65536
{caps}
[Install]
WantedBy=multi-user.target
"""


def setup_unit(binary: str, cfg: dict, force: bool) -> None:
    shipped = package_unit() if not DRY_RUN else None
    if shipped:
        warn(f"Package ships its own unit: {shipped}")

    if os.path.isfile(UNIT_PATH):
        current = get_unit_envoy_binary()
        if not force:
            info(f"Existing unit kept: {UNIT_PATH} (ExecStart binary: {current or 'unknown'})")
            if current and os.path.realpath(current) != os.path.realpath(binary):
                warn(f"The unit still runs {current}, not the apt binary {binary}.")
                warn("Run again with --force-unit to switch the unit to the apt binary (a backup is kept).")
            return
        backup = f"{UNIT_PATH}.bak-{datetime.now():%Y%m%d-%H%M%S}"
        info(f"Backing up existing unit -> {backup}")
        if not DRY_RUN:
            shutil.copy2(UNIT_PATH, backup)

    info(f"Writing systemd unit -> {UNIT_PATH}")
    write_file(UNIT_PATH, render_unit(binary, cfg))
    run(['systemctl', 'daemon-reload'])


def enable_service(cfg: dict) -> None:
    config_path = (cfg.get('envoy') or {}).get('config_output', DEFAULT_CONFIG_OUTPUT)
    run(['systemctl', 'enable', 'envoy'])
    if os.path.isfile(config_path):
        info(f"Config found ({config_path}) — restarting envoy")
        run(['systemctl', 'restart', 'envoy'])
    else:
        warn(f"No envoy config at {config_path} yet — service enabled but not started.")
        print("[i] Next steps:")
        print("[i]   sudo python3 generate.py --bootstrap --reload   # with Let's Encrypt")
        print("[i]   sudo python3 generate.py --reload               # with provided certificates only")


# ============================================================
# Main
# ============================================================

def main():
    global DRY_RUN
    parser = argparse.ArgumentParser(
        description='Envoy Installer — installs envoy from apt.envoyproxy.io and sets up the systemd unit'
    )
    parser.add_argument('--config', default=DEFAULT_CONFIG,
                        help=f'Path to config.yaml (default: {DEFAULT_CONFIG})')
    parser.add_argument('--force-unit', action='store_true',
                        help=f'Replace an existing {UNIT_PATH} (a timestamped backup is kept)')
    parser.add_argument('--no-unit', action='store_true',
                        help='Only install the package, do not touch the systemd unit')
    parser.add_argument('--dry-run', action='store_true',
                        help='Show what would be done without changing anything')
    args = parser.parse_args()
    DRY_RUN = args.dry_run

    if os.geteuid() != 0 and not DRY_RUN:
        die("must be run as root (sudo)")
    if not shutil.which('apt-get') and not DRY_RUN:
        die("apt-get not found — only Debian/Ubuntu are supported")

    cfg = load_config(args.config)

    existing, source = find_envoy_binary(cfg)
    if existing:
        version = get_envoy_version(existing) or 'unknown version'
        info(f"Existing envoy found: {existing} ({version}, via {source})")

    codename = resolve_codename(cfg)
    install_prerequisites()
    install_repo_key()
    install_repo_source(codename)
    install_package()

    binary = package_binary() if not DRY_RUN else '/usr/bin/envoy'
    if not binary:
        die("envoy package installed, but no envoy binary found in 'dpkg -L envoy'")
    info(f"apt envoy binary: {binary} ({get_envoy_version(binary) if not DRY_RUN else 'dry-run'})")

    if existing and os.path.realpath(existing) != os.path.realpath(binary):
        warn(f"A second envoy binary exists: {existing}")
        warn("It is no longer updated. Remove it once the service runs the apt binary.")

    cfg_binary = (cfg.get('envoy') or {}).get('binary')
    if cfg_binary and os.path.realpath(cfg_binary) != os.path.realpath(binary):
        warn(f"config.yaml sets envoy.binary: {cfg_binary} — change it to {binary} or remove the line")

    if not args.no_unit:
        setup_unit(binary, cfg, args.force_unit)
        enable_service(cfg)

    info("Done. Run 'sudo python3 preflight.py' to verify the setup.")
    print("[i] Updates: apt update && apt upgrade, then: systemctl restart envoy")


if __name__ == '__main__':
    main()
