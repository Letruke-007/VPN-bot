#!/usr/bin/env python3
import argparse
import ipaddress
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import qrcode
from dotenv import load_dotenv


WG_CONFIG_PATH = Path(os.getenv("WG_CONFIG_PATH", "/etc/wireguard/wg0.conf"))
PEERS_DIR = Path(os.getenv("PEERS_DIR", "/etc/wireguard/peers"))
DNS_SERVERS = os.getenv("WG_DNS", "77.88.8.8, 77.88.8.1")


def run_checked(cmd: list[str], *, stdin_text: str | None = None) -> str:
    result = subprocess.run(
        cmd,
        input=stdin_text,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"Command failed ({result.returncode}): {' '.join(cmd)}\n{result.stderr.strip()}"
        )
    return result.stdout.strip()


def parse_value(text: str, key: str, section: str) -> str | None:
    pattern = rf"(?ms)^\[{re.escape(section)}\]\s+(.*?)(?=^\[|\Z)"
    match = re.search(pattern, text)
    if not match:
        return None
    block = match.group(1)
    value_match = re.search(rf"^\s*{re.escape(key)}\s*=\s*(.+?)\s*$", block, flags=re.MULTILINE)
    return value_match.group(1).strip() if value_match else None


def parse_server_config() -> tuple[ipaddress.IPv4Interface, int, str]:
    text = WG_CONFIG_PATH.read_text(encoding="utf-8")

    address_raw = parse_value(text, "Address", "Interface")
    listen_port_raw = parse_value(text, "ListenPort", "Interface")
    private_key = parse_value(text, "PrivateKey", "Interface")

    if not address_raw or not listen_port_raw or not private_key:
        raise RuntimeError(f"Incomplete WireGuard config: {WG_CONFIG_PATH}")

    server_iface = ipaddress.ip_interface(address_raw.split(",")[0].strip())
    if not isinstance(server_iface, ipaddress.IPv4Interface):
        raise RuntimeError("Only IPv4 WireGuard networks are supported by this script")

    server_public_key = run_checked(["wg", "pubkey"], stdin_text=private_key + "\n")
    return server_iface, int(listen_port_raw), server_public_key


def used_ips_from_config(network: ipaddress.IPv4Network) -> set[ipaddress.IPv4Address]:
    text = WG_CONFIG_PATH.read_text(encoding="utf-8")
    used: set[ipaddress.IPv4Address] = set()
    for match in re.finditer(r"^\s*AllowedIPs\s*=\s*([^\n#]+)", text, flags=re.MULTILINE):
        for item in match.group(1).split(","):
            item = item.strip()
            if not item:
                continue
            try:
                addr = ipaddress.ip_network(item, strict=False)
            except ValueError:
                continue
            if isinstance(addr, ipaddress.IPv4Network) and addr.prefixlen == 32 and addr.network_address in network:
                used.add(addr.network_address)
    return used


def choose_client_ip(network: ipaddress.IPv4Network, reserved: set[ipaddress.IPv4Address]) -> ipaddress.IPv4Address:
    for host in network.hosts():
        if host in reserved:
            continue
        return host
    raise RuntimeError(f"No free IPs left in {network}")


def set_file_mode(path: Path, mode: int) -> None:
    current = path.stat().st_mode
    if stat.S_IMODE(current) != mode:
        path.chmod(mode)


def generate_keypair() -> tuple[str, str]:
    private_key = run_checked(["wg", "genkey"])
    public_key = run_checked(["wg", "pubkey"], stdin_text=private_key + "\n")
    return private_key, public_key


def parse_endpoint_port(raw_value: str | None, default_port: int) -> int:
    if not raw_value:
        return default_port

    match = re.search(r"\d+", raw_value)
    if not match:
        return default_port
    return int(match.group(0))


def build_client_config(
    client_private_key: str,
    client_ip: ipaddress.IPv4Address,
    server_public_key: str,
    endpoint_host: str | None,
    endpoint_port: int,
) -> str:
    lines = [
        "[Interface]",
        f"PrivateKey = {client_private_key}",
        f"Address = {client_ip}/32",
        f"DNS = {DNS_SERVERS}",
        "",
        "[Peer]",
        f"PublicKey = {server_public_key}",
    ]
    if endpoint_host:
        lines.append(f"Endpoint = {endpoint_host}:{endpoint_port}")
    lines.extend(
        [
            "AllowedIPs = 0.0.0.0/0, ::/0",
            "PersistentKeepalive = 25",
            "",
        ]
    )
    return "\n".join(lines)


def peer_present(interface: str, public_key: str) -> bool:
    try:
        peers = run_checked(["wg", "show", interface, "peers"])
    except RuntimeError:
        return False
    return public_key in peers.split()


def sync_peer(interface: str, public_key: str, client_ip: ipaddress.IPv4Address) -> None:
    if not peer_present(interface, public_key):
        run_checked(["wg", "set", interface, "peer", public_key, "allowed-ips", f"{client_ip}/32"])
    run_checked(["wg-quick", "save", interface])


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate a WireGuard peer for Telegram user ID")
    parser.add_argument("tg_id", type=int)
    args = parser.parse_args()

    if os.geteuid() != 0:
        print("This script must run as root", file=sys.stderr)
        return 1

    load_dotenv(PEERS_DIR / ".env")

    PEERS_DIR.mkdir(parents=True, exist_ok=True)

    conf_path = PEERS_DIR / f"tg{args.tg_id}.conf"
    png_path = PEERS_DIR / f"tg{args.tg_id}.png"
    key_path = PEERS_DIR / f"tg{args.tg_id}.key"
    pub_path = PEERS_DIR / f"tg{args.tg_id}.pub"
    ip_path = PEERS_DIR / f"tg{args.tg_id}.ip"

    server_iface, listen_port, server_public_key = parse_server_config()
    reserved_ips = used_ips_from_config(server_iface.network)
    reserved_ips.add(server_iface.ip)

    endpoint_host = os.getenv("WG_ENDPOINT_HOST") or None
    endpoint_port = parse_endpoint_port(os.getenv("WG_ENDPOINT_PORT"), listen_port)

    if conf_path.exists() and png_path.exists() and key_path.exists() and pub_path.exists() and ip_path.exists():
        client_public_key = pub_path.read_text(encoding="utf-8").strip()
        client_ip = ipaddress.ip_address(ip_path.read_text(encoding="utf-8").strip())
        sync_peer("wg0", client_public_key, client_ip)
        return 0

    client_ip = choose_client_ip(server_iface.network, reserved_ips)
    client_private_key, client_public_key = generate_keypair()

    client_config = build_client_config(
        client_private_key=client_private_key,
        client_ip=client_ip,
        server_public_key=server_public_key,
        endpoint_host=endpoint_host,
        endpoint_port=endpoint_port,
    )

    conf_path.write_text(client_config, encoding="utf-8")
    key_path.write_text(client_private_key + "\n", encoding="utf-8")
    pub_path.write_text(client_public_key + "\n", encoding="utf-8")
    ip_path.write_text(str(client_ip) + "\n", encoding="utf-8")

    set_file_mode(conf_path, 0o600)
    set_file_mode(key_path, 0o600)
    set_file_mode(pub_path, 0o644)
    set_file_mode(ip_path, 0o644)

    qrcode.make(client_config).save(png_path)
    set_file_mode(png_path, 0o644)

    sync_peer("wg0", client_public_key, client_ip)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
