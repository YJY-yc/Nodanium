# Copyright (c) 2025-2026 YUJY(YJY-yc)
# This file is licensed under the MIT License.
# SPDX-License-Identifier: MIT
import wx
import os
import re
import sys
import csv
import math
import time
import socket
import shutil
import struct
import ipaddress
import platform
import threading
import subprocess
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed, wait

import ProcUtil
import Adminchecker

sys_type = platform.system()

_MAX_HOSTS = 65536
_MAX_AUTO_HOSTS = 1024
_MAX_CONNECTS = 200000
_PING_WORKERS = 64
_PING_WORKERS_MAX = 256
_CONNECT_WORKERS = 200
_CONNECT_WORKERS_MAX = 1000
_PORT_SCAN_TIMEOUT = 0.8
_PING_TIMEOUT = 1.0
_BANNER_TIMEOUT = 1.0
_BANNER_LIMIT = 256

_FLUSH_INTERVAL = 0.3
_TCP_PORTS = [80, 443, 22, 21, 23, 25, 53, 110, 143, 3306, 3389, 8080]


def _run_cmd(cmd, timeout=10):
    try:
        proc = ProcUtil.popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              stdin=subprocess.DEVNULL, text=True, encoding='utf-8', errors='replace')
        out, _ = proc.communicate(timeout=timeout)
        return proc.returncode or 0, out or ''
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.communicate()
        except Exception:
            pass
        return -1, ''
    except Exception as e:
        logging.warning(f"命令执行失败: {cmd} - {e}")
        return -1, ''


def is_admin():
    try:
        return bool(Adminchecker.is_admin())
    except Exception:
        return False


_VIRTUAL_KEYS = (
    'virbr', 'lxc', 'lxd', 'docker', 'veth', 'br-', 'vmnet', 'vboxnet', 'vbox',
    'loopback', 'zt', 'tun', 'tap', 'tailscale', 'utun', 'wsl', 'hyper-v', 'vethernet',
)


def _is_virtual_iface(name, ip):
    lower = (name or '').lower()
    if any(key in lower for key in _VIRTUAL_KEYS):
        return True
    if lower.startswith(('lo', 'vir', 'docker', 'veth', 'br-')):
        return True
    return ip.startswith(('10.0.2.', '10.0.3.'))


def local_networks():
    candidates = []
    try:
        import psutil
        stats = psutil.net_if_stats()
        for name, addrs in psutil.net_if_addrs().items():
            st = stats.get(name)
            running = bool(st.isup) if st is not None else True
            for addr in addrs:
                if addr.family != socket.AF_INET:
                    continue
                ip = addr.address
                if not ip or ip.startswith('127.'):
                    continue
                mask = getattr(addr, 'netmask', None)
                try:
                    net = ipaddress.IPv4Network(f"{ip}/{mask}", strict=False)
                except Exception:
                    continue
                if net.num_addresses < 4:
                    continue
                candidates.append({'iface': name, 'ip': ip, 'network': str(net),
                                   'virtual': _is_virtual_iface(name, ip),
                                   'up': running})
    except Exception as e:
        logging.warning(f"枚举本机网段失败: {e}")
    candidates.sort(key=lambda c: (c['virtual'], not c['up'], c['network']))
    return candidates


def _config():
    try:
        import AppConfig
        return AppConfig.load()
    except Exception as e:
        logging.warning(f"读取扫描设置失败: {e}")
        return {}


def default_network():
    nets = local_networks()
    if not nets:
        return None
    real = [n for n in nets if not n['virtual'] and n['up']]
    if not real:
        real = [n for n in nets if not n['virtual']] or nets
    return real[0]


def scan_preferences():
    data = _config()
    return {
        'auto_start': bool(data.get('scan_auto_start', True)),
        'default_network': not (data.get('scan_host_network') or '').strip(),
        'wifi_auto': bool(data.get('scan_wifi_auto', True)),
    }


def _addr_to_hosts(token):
    host = token.strip()
    if not host:
        raise ValueError("空目标")
    try:
        if '/' in host:
            net = ipaddress.IPv4Network(host, strict=False)
            if net.num_addresses > _MAX_HOSTS:
                raise ValueError(f"网段过大，超过上限 {_MAX_HOSTS}")
            return [str(h) for h in net.hosts()]
        if '-' in host:
            first, last = [x.strip() for x in host.split('-', 1)]
            start = ipaddress.IPv4Address(first)
            end = ipaddress.IPv4Address(last) if '.' in last else \
                ipaddress.IPv4Address(f"{first.rsplit('.', 1)[0]}.{last}")
            if int(end) < int(start):
                raise ValueError(f"网段起止颠倒: {host}")
            if int(end) - int(start) + 1 > _MAX_HOSTS:
                raise ValueError(f"网段过大，超过上限 {_MAX_HOSTS}")
            return [str(ipaddress.IPv4Address(i)) for i in range(int(start), int(end) + 1)]
        ipaddress.IPv4Address(host)
        return [host]
    except ValueError as e:
        if isinstance(e, ValueError) and '目标' in str(e):
            raise
        raise ValueError(f"目标格式无效: {host}")


def parse_targets(text, resolve=False):
    hosts = []
    seen = set()
    for raw in re.split(r'[\s,;]+', text or ''):
        token = raw.strip()
        if not token:
            continue
        if resolve and _looks_like_host(token):
            ip = _resolve_host(token)
            if not ip:
                raise ValueError(f"无法解析目标: {token}")
            token = ip
        for ip in _addr_to_hosts(token):
            if ip not in seen:
                seen.add(ip)
                hosts.append(ip)
        if len(hosts) > _MAX_HOSTS:
            raise ValueError(f"目标数量超过上限 {_MAX_HOSTS}")
    if not hosts:
        raise ValueError("请输入目标")
    return hosts


def _port_token(token):
    token = token.strip()
    if not token:
        return []
    if '-' in token:
        first, last = token.split('-', 1)
        try:
            start, end = int(first), int(last)
        except ValueError:
            raise ValueError(f"端口范围无效: {token}")
        if start < 1 or end > 65535 or start > end:
            raise ValueError(f"端口范围无效: {token}")
        return list(range(start, end + 1))
    try:
        port = int(token)
    except ValueError:
        raise ValueError(f"端口格式无效: {token}")
    if port < 1 or port > 65535:
        raise ValueError(f"端口超出范围: {token}")
    return [port]


def parse_ports(text):
    ports = set()
    for raw in re.split(r'[\s,;]+', text or ''):
        if not raw.strip():
            continue
        try:
            ports.update(_port_token(raw))
        except ValueError:
            raise
        except Exception:
            raise ValueError(f"端口格式无效: {raw}")
    if not ports:
        raise ValueError("请输入端口或端口范围")
    return sorted(ports)


def _looks_like_host(token):
    if '/' in token or '-' in token:
        return False
    try:
        ipaddress.IPv4Address(token)
        return False
    except Exception:
        return bool(re.fullmatch(r'[A-Za-z0-9_.*\-]+', token))


def parse_targets_and_ports(target_text, port_text):
    hosts = parse_targets(target_text, resolve=True)
    ports = parse_ports(port_text)
    return hosts, ports


_PING_FALLBACK = {'busybox': None}
_BUILTIN_SERVICES = {
    7: 'echo', 20: 'ftp-data', 21: 'ftp', 22: 'ssh', 23: 'telnet', 25: 'smtp', 53: 'domain',
    67: 'dhcp', 69: 'tftp', 80: 'http', 110: 'pop3', 111: 'rpcbind', 123: 'ntp', 135: 'msrpc',
    137: 'netbios-ns', 139: 'netbios-ssn', 143: 'imap', 161: 'snmp', 389: 'ldap', 443: 'https',
    445: 'microsoft-ds', 465: 'smtps', 500: 'isakmp', 512: 'exec', 513: 'login', 514: 'shell',
    587: 'submission', 631: 'ipp', 636: 'ldaps', 873: 'rsync', 993: 'imaps', 995: 'pop3s',
    1080: 'socks', 1433: 'ms-sql-s', 1521: 'oracle', 1723: 'pptp', 2049: 'nfs', 2375: 'docker',
    3000: 'http-alt', 3306: 'mysql', 3389: 'ms-wbt-server', 5000: 'http-alt', 5432: 'postgresql',
    5601: 'kibana', 5900: 'rfb', 5985: 'wsman', 6379: 'redis', 7001: 'weblogic', 8000: 'http-alt',
    8080: 'http-proxy', 8081: 'http-alt', 8443: 'https-alt', 8888: 'http-alt', 9000: 'http-alt',
    9090: 'http-alt', 9200: 'elasticsearch', 11211: 'memcache', 27017: 'mongodb',
}


def _ping_commands(ip, timeout):
    wait_s = max(1, int(round(timeout)))
    wait_ms = max(1, int(timeout * 1000))
    if sys_type == 'Windows':
        return [['ping', '-n', '1', '-w', str(wait_ms), ip]], re.compile(r'[<=](\d+)\s*ms')
    pattern = re.compile(r'time[=<]([\d.]+)\s*ms')
    commands = [['ping', '-c', '1', '-W', str(wait_s), ip]]
    fallback = _PING_FALLBACK['busybox']
    if fallback is None:
        fallback = _PING_FALLBACK['busybox'] = bool(shutil.which('busybox'))
    if fallback:
        commands.append(['busybox', 'ping', '-c', '1', '-W', str(wait_s), ip])
    return commands, pattern


def ping_host(ip, timeout=_PING_TIMEOUT):
    commands, pattern = _ping_commands(ip, timeout)
    for cmd in commands:
        proc = None
        try:
            proc = ProcUtil.popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  stdin=subprocess.DEVNULL, text=True, encoding='utf-8', errors='replace')
            out, _ = proc.communicate(timeout=timeout + 3)
        except Exception:
            if proc is not None:
                try:
                    proc.kill()
                    proc.communicate()
                except Exception:
                    pass
            continue
        if proc.returncode != 0:
            continue
        match = pattern.search(out or '')
        return True, (float(match.group(1)) if match else None)
    return False, None


def _normalize_mac(mac):
    parts = re.split(r'[:-]', (mac or '').strip())
    if len(parts) != 6:
        return ''
    try:
        if not all(re.fullmatch(r'[0-9A-Fa-f]{1,2}', p) for p in parts):
            return ''
        return ':'.join(p.upper().rjust(2, '0') for p in parts)
    except Exception:
        return ''


def read_arp_table():
    entries = {}
    if sys_type == 'Windows':
        code, out = _run_cmd(['arp', '-a'])
        for line in out.splitlines():
            tokens = line.split()
            if len(tokens) >= 2 and re.fullmatch(r'\d{1,3}(\.\d{1,3}){3}', tokens[0]):
                mac = _normalize_mac(tokens[1])
                if mac:
                    entries[tokens[0]] = mac
    else:
        code, out = _run_cmd(['ip', 'neigh', 'show'])
        if code != 0 or not out.strip():
            code, out = _run_cmd(['arp', '-n'])
            for line in out.splitlines():
                parts = line.split()
                if len(parts) >= 4 and re.fullmatch(r'\d{1,3}(\.\d{1,3}){3}', parts[0]):
                    if 'incomplete' in line:
                        continue
                    mac = _normalize_mac(parts[2])
                    if mac:
                        entries[parts[0]] = mac
        else:
            for line in out.splitlines():
                parts = line.split()
                if not parts or not re.fullmatch(r'\d{1,3}(\.\d{1,3}){3}', parts[0]):
                    continue
                if 'lladdr' not in parts or 'FAILED' in parts or 'INCOMPLETE' in parts:
                    continue
                mac = _normalize_mac(parts[parts.index('lladdr') + 1])
                if mac:
                    entries[parts[0]] = mac
    return entries


def scapy_available():
    try:
        import scapy  # noqa: F401
        return True
    except Exception:
        return False


def scapy_install_hint():
    if sys.platform.startswith('win'):
        return 'pip install scapy'
    return 'pip install --user scapy'


def _iface_for_ip(ip):
    try:
        import psutil
        for name, addrs in psutil.net_if_addrs().items():
            for addr in addrs:
                if addr.family != socket.AF_INET or not addr.address:
                    continue
                try:
                    net = ipaddress.IPv4Network(f"{addr.address}/{addr.netmask}", strict=False)
                except Exception:
                    continue
                if ipaddress.IPv4Address(ip) in net:
                    return name
    except Exception:
        pass
    return None


def _group_by_iface(targets):
    groups = {}
    for ip in targets:
        groups.setdefault(_iface_for_ip(ip), []).append(ip)
    return groups


def arp_sweep(hosts, timeout=2.0, stop_event=None, progress=None):
    from scapy.all import ARP, Ether, srp
    targets = list(hosts)
    result = {}
    done = 0
    batch = 64
    for iface, group in _group_by_iface(targets).items():
        for i in range(0, len(group), batch):
            if stop_event is not None and stop_event.is_set():
                return result
            chunk = group[i:i + batch]
            kwargs = {'timeout': timeout, 'verbose': False, 'retry': 0}
            if iface:
                kwargs['iface'] = iface
            try:
                answered, _ = srp(Ether(dst='ff:ff:ff:ff:ff:ff') / ARP(pdst=chunk), **kwargs)
            except Exception as e:
                logging.warning(f"ARP 扫描失败: {e}")
                answered = []
            for _, rcv in answered:
                result[rcv.psrc] = _normalize_mac(rcv.hwsrc)
            done += len(chunk)
            if progress:
                progress(done, result)
    return result


def tcp_trigger(hosts, ports=(80, 443, 22, 445, 139, 53), timeout=0.3,
                workers=64, stop_event=None):
    tasks = [(ip, port) for ip in hosts for port in ports]

    def probe(task):
        if stop_event is not None and stop_event.is_set():
            return
        ip, port = task
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect_ex((ip, port))
        except Exception:
            pass
        finally:
            try:
                sock.close()
            except Exception:
                pass

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(probe, tasks))


_NAME_CACHE = {}
_NAME_LOCK = threading.Lock()


def _dns_encode_name(name):
    out = b''
    for part in name.strip('.').split('.'):
        if part:
            out += bytes([len(part)]) + part.encode('ascii', 'ignore')
    return out + b'\x00'


def _dns_read_name(data, offset):
    labels = []
    end = offset
    jumped = False
    hops = 0
    while offset < len(data):
        length = data[offset]
        if length & 0xC0 == 0xC0:
            if not jumped:
                end = offset + 2
            offset = ((length & 0x3F) << 8) | data[offset + 1]
            jumped = True
            hops += 1
            if hops > 12:
                break
            continue
        if length == 0:
            if not jumped:
                end = offset + 1
            break
        offset += 1
        labels.append(data[offset:offset + length].decode('utf-8', 'replace'))
        offset += length
    return '.'.join(labels), end


def _dns_ptr_name(data):
    try:
        qdcount = struct.unpack('>H', data[4:6])[0]
        ancount = struct.unpack('>H', data[6:8])[0]
        offset = 12
        for _ in range(qdcount):
            _, offset = _dns_read_name(data, offset)
            offset += 4
        for _ in range(ancount):
            _, offset = _dns_read_name(data, offset)
            rtype, _, _, rdlen = struct.unpack('>HHIH', data[offset:offset + 10])
            offset += 10
            if rtype == 12:
                name, _ = _dns_read_name(data, offset)
                if name:
                    return name
            offset += rdlen
    except Exception:
        pass
    return ''


def _mdns_lookup(ip, timeout=0.6):
    sock = None
    try:
        rev = '.'.join(reversed(ip.split('.'))) + '.in-addr.arpa'
        query = struct.pack('>HHHHHH', 0, 0, 1, 0, 0, 0)
        query += _dns_encode_name(rev) + struct.pack('>HH', 12, 1)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sock.settimeout(timeout)
        sock.sendto(query, ('224.0.0.251', 5353))
        deadline = time.time() + timeout
        while time.time() < deadline:
            data, addr = sock.recvfrom(2048)
            if addr[0] != ip:
                continue
            name = _dns_ptr_name(data)
            if name:
                return name[:-6] if name.lower().endswith('.local') else name
    except Exception:
        return ''
    finally:
        if sock is not None:
            sock.close()
    return ''


def _netbios_lookup(ip, timeout=0.5):
    sock = None
    try:
        raw = b'*' + b'\x00' * 15
        enc = bytearray()
        for byte in raw:
            enc.append(ord('A') + (byte >> 4))
            enc.append(ord('A') + (byte & 0x0F))
        packet = struct.pack('>HHHHHH', 0x1234, 0, 1, 0, 0, 0)
        packet += bytes([32]) + bytes(enc) + b'\x00' + struct.pack('>HH', 0x0021, 0x0001)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(timeout)
        sock.sendto(packet, (ip, 137))
        data, _ = sock.recvfrom(2048)
        _, offset = _dns_read_name(data, 12)
        offset += 4
        _, offset = _dns_read_name(data, offset)
        offset += 10
        count = data[offset]
        offset += 1
        fallback = ''
        for _ in range(count):
            raw_name = data[offset:offset + 16].rstrip(b'\x00 ').decode('ascii', 'replace')
            kind = data[offset + 16]
            offset += 18
            if not raw_name:
                continue
            if kind == 0x00 and not raw_name.startswith('__'):
                return raw_name
            if not fallback and kind == 0x20:
                fallback = raw_name
        return fallback
    except Exception:
        return ''
    finally:
        if sock is not None:
            sock.close()


def _avahi_lookup(ip):
    exe = shutil.which('avahi-resolve')
    if not exe:
        return ''
    code, out = _run_cmd([exe, '-a', ip], timeout=1.2)
    if code != 0:
        return ''
    parts = out.strip().split()
    return parts[-1] if len(parts) >= 2 else ''


def _netbios_tool(ip):
    if sys_type == 'Windows':
        code, out = _run_cmd(['nbtstat', '-A', ip], timeout=1.5)
        if code != 0:
            return ''
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 3 and '<00>' in parts[1] and parts[2].upper() == 'UNIQUE':
                return parts[0].strip()
        return ''
    exe = shutil.which('nmblookup')
    if not exe:
        return ''
    code, out = _run_cmd([exe, '-A', ip], timeout=1.5)
    for line in out.splitlines():
        if '<00>' not in line or '__MSBROWSE__' in line:
            continue
        parts = line.split()
        if parts:
            return parts[0].strip()
    return ''


def reverse_lookup(ip):
    with _NAME_LOCK:
        if ip in _NAME_CACHE:
            return _NAME_CACHE[ip]
    name = ''
    try:
        name = socket.gethostbyaddr(ip)[0]
    except Exception:
        name = ''
    if not name or name == ip:
        try:
            name = (_mdns_lookup(ip) or _netbios_lookup(ip)
                    or _avahi_lookup(ip) or _netbios_tool(ip))
        except Exception as e:
            logging.warning(f"主机名解析失败: {ip} - {e}")
            name = ''
    if name == ip:
        name = ''
    with _NAME_LOCK:
        _NAME_CACHE[ip] = name
    return name


def service_name(port):
    if port not in _SERVICE_CACHE:
        name = ''
        try:
            name = socket.getservbyport(port, 'tcp')
        except Exception:
            name = ''
        _SERVICE_CACHE[port] = name or _BUILTIN_SERVICES.get(port, '')
    return _SERVICE_CACHE[port]


def _read_banner(sock):
    old = sock.gettimeout()
    try:
        sock.settimeout(_BANNER_TIMEOUT)
        data = sock.recv(_BANNER_LIMIT)
        return data.decode('utf-8', errors='replace').strip().replace('\r', ' ').replace('\n', ' ')
    except Exception:
        return ''
    finally:
        try:
            sock.settimeout(old)
        except Exception:
            pass


def tcp_probe(ip, port, timeout=_PORT_SCAN_TIMEOUT, banner=False):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    start = time.perf_counter()
    try:
        if sock.connect_ex((ip, port)) != 0:
            return None
        elapsed = (time.perf_counter() - start) * 1000
        text = _read_banner(sock) if banner else ''
        return elapsed, text
    except Exception:
        return None
    finally:
        try:
            sock.close()
        except Exception:
            pass


def _resolve_host(host):
    try:
        ipaddress.IPv4Address(host)
        return host
    except Exception:
        pass
    try:
        return socket.gethostbyname(host)
    except Exception:
        return None


def _blank(value):
    if value is None or value == '':
        return '-'
    return value


def _sort_ip(text):
    try:
        return (0, int(ipaddress.IPv4Address(text)))
    except Exception:
        return (1, 0)


_SERVICE_CACHE = {}


def _write_csv(path, header, rows):
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)


def confirm_scope(parent):
    answer = wx.MessageBox(
        "本次扫描范围较大。\n请确认目标属于自有网络或已获授权范围，仅对已授权目标继续。",
        "确认扫描范围", wx.YES_NO | wx.ICON_QUESTION, parent)
    return answer == wx.YES


# ==================== WiFi 扫描 ====================

_WIFI_SCAN_TIMEOUT = 30
_WIFI_BAND_24 = '2.4 GHz'
_WIFI_BAND_5 = '5 GHz'
_WIFI_BAND_6 = '6 GHz'
_WIFI_5G_TICKS = (32, 42, 54, 66, 78, 90, 112, 124, 136, 148, 160, 171)
_WIFI_5G_ANCHORS = tuple((5000 + 5 * label, label) for label in _WIFI_5G_TICKS)
_WIFI_COLORS = (
    (43, 108, 176),
    (128, 90, 213),
    (56, 161, 105),
    (221, 107, 32),
    (229, 62, 62),
    (49, 151, 149),
    (159, 122, 234),
    (214, 158, 46),
    (66, 153, 225),
    (72, 187, 120),
    (237, 100, 166),
    (113, 128, 150),
)


def _wifi_swatch(colour, size=14):
    bitmap = wx.Bitmap(size, size)
    dc = wx.MemoryDC(bitmap)
    dc.SetBackground(wx.Brush(wx.Colour(255, 255, 255)))
    dc.Clear()
    gc = wx.GraphicsContext.Create(dc)
    if gc is not None:
        pen_colour = wx.Colour(colour[0], colour[1], colour[2])
        gc.SetBrush(wx.Brush(pen_colour))
        gc.SetPen(wx.Pen(pen_colour, 1))
        gc.DrawRoundedRectangle(1, 1, size - 2, size - 2, 3)
        del gc
    dc.SelectObject(wx.NullBitmap)
    return bitmap


def _run_cmd_text(cmd, timeout=_WIFI_SCAN_TIMEOUT):
    proc = None
    try:
        proc = ProcUtil.popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              stdin=subprocess.DEVNULL)
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode or 0, _decode_console(out), _decode_console(err)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.communicate()
        except Exception:
            pass
        return -1, '', '命令超时'
    except Exception as e:
        return -1, '', str(e)


def _dbm_from_percent(percent):
    try:
        value = float(percent)
    except (TypeError, ValueError):
        return -100
    return max(-100, min(-10, int(round(value / 2.0 - 100))))


def _percent_from_dbm(dbm):
    return max(0, min(100, int(round((float(dbm) + 100) * 2))))


def _wifi_band(freq):
    try:
        freq = int(freq)
    except (TypeError, ValueError):
        return ''
    if 2400 <= freq < 2500:
        return _WIFI_BAND_24
    if 4900 <= freq < 5925:
        return _WIFI_BAND_5
    if 5925 <= freq < 7125:
        return _WIFI_BAND_6
    return ''


def _wifi_freq_for(channel, band=''):
    try:
        channel = int(channel)
    except (TypeError, ValueError):
        return 0
    if channel <= 0:
        return 0
    if band == _WIFI_BAND_6:
        return 5950 + 5 * channel
    if channel <= 14:
        return 2484 if channel == 14 else 2407 + 5 * channel
    return 5000 + 5 * channel


def _wifi_channel_for(freq):
    try:
        freq = int(freq)
    except (TypeError, ValueError):
        return 0
    if 2400 <= freq < 2500:
        return 14 if freq >= 2480 else max(1, int(round((freq - 2407) / 5.0)))
    if 4900 <= freq < 5925:
        return max(1, int(round((freq - 5000) / 5.0)))
    if 5925 <= freq < 7125:
        return max(1, int(round((freq - 5950) / 5.0)))
    return 0


def _wifi_mac(text):
    raw = re.sub(r'[^0-9a-fA-F]', '', text or '')
    if len(raw) != 12:
        return (text or '').strip()
    return ':'.join(raw[i:i + 2] for i in range(0, 12, 2)).upper()


def _wifi_entry(ssid, bssid='', signal=None, percent=None, channel=None,
                freq=None, width=None, security='', in_use=False):
    if signal is None:
        signal = _dbm_from_percent(percent)
    try:
        signal = max(-100, min(-10, int(round(float(signal)))))
    except (TypeError, ValueError):
        signal = -100
    try:
        channel = int(channel) if channel else 0
    except (TypeError, ValueError):
        channel = 0
    try:
        freq = int(float(freq)) if freq else 0
    except (TypeError, ValueError):
        freq = 0
    if not freq:
        freq = _wifi_freq_for(channel)
    band = _wifi_band(freq)
    if not channel:
        channel = _wifi_channel_for(freq)
    if not band and channel <= 14:
        band = _WIFI_BAND_24
    if band == _WIFI_BAND_24 and channel == 14:
        freq = 2484
    try:
        width = int(width or 20)
    except (TypeError, ValueError):
        width = 20
    width = max(5, min(320, width))
    ssid = (ssid or '').strip() or '(隐藏)'
    security = (security or '').strip()
    if security in ('', '--', '开放', 'Open'):
        security = '开放'
    return {
        'ssid': ssid,
        'bssid': _wifi_mac(bssid),
        'signal': signal,
        'percent': _percent_from_dbm(signal),
        'channel': channel,
        'freq': freq,
        'band': band,
        'width': width,
        'security': security,
        'in_use': bool(in_use),
    }


def _finalize_wifi(networks):
    merged = {}
    for net in networks:
        key = net.get('bssid') or f"{net.get('ssid')}|{net.get('freq')}|{net.get('channel')}"
        hit = merged.get(key)
        if hit is None:
            merged[key] = net
            continue
        if net.get('signal', -100) > hit.get('signal', -100):
            hit['signal'] = net['signal']
            hit['percent'] = net['percent']
        for field in ('ssid', 'bssid', 'channel', 'freq', 'band', 'width', 'security'):
            if not hit.get(field) and net.get(field):
                hit[field] = net[field]
        hit['in_use'] = hit.get('in_use') or net.get('in_use')
    result = list(merged.values())
    order = {_WIFI_BAND_24: 0, _WIFI_BAND_5: 1, _WIFI_BAND_6: 2}
    result.sort(key=lambda item: (order.get(item.get('band'), 3),
                                  -item.get('signal', -100),
                                  item.get('channel') or 0))
    for index, net in enumerate(result):
        net['color'] = _WIFI_COLORS[index % len(_WIFI_COLORS)]
    return result


def _nmcli_split(line):
    fields, buf, index = [], [], 0
    while index < len(line):
        char = line[index]
        if char == '\\' and index + 1 < len(line):
            buf.append(line[index + 1])
            index += 2
            continue
        if char == ':':
            fields.append(''.join(buf))
            buf = []
            index += 1
            continue
        buf.append(char)
        index += 1
    fields.append(''.join(buf))
    return fields


def _nmcli_wifi_scan():
    cmd = ['nmcli', '-t', '-f', 'IN-USE,SSID,BSSID,SIGNAL,CHAN,FREQ,SECURITY',
           'device', 'wifi', 'list', '--rescan', 'yes']
    code, out, err = _run_cmd_text(cmd, timeout=_WIFI_SCAN_TIMEOUT)
    if code != 0:
        raise RuntimeError((err or out).strip() or f'nmcli 退出码 {code}')
    networks = []
    for line in out.splitlines():
        if not line.strip():
            continue
        fields = _nmcli_split(line)
        if len(fields) < 7:
            continue
        in_use, ssid, bssid, signal, channel, freq, security = fields[:7]
        chan_match = re.search(r'\d+', channel)
        freq_match = re.search(r'\d+', freq)
        networks.append(_wifi_entry(
            ssid, bssid, percent=signal,
            channel=int(chan_match.group()) if chan_match else None,
            freq=int(freq_match.group()) if freq_match else None,
            security=security, in_use=in_use.strip() == '*'))
    return networks


def _wifi_ifaces():
    names = []
    base = '/sys/class/net'
    try:
        for name in os.listdir(base):
            if os.path.isdir(os.path.join(base, name, 'wireless')) and name not in names:
                names.append(name)
    except Exception:
        pass
    if not names and shutil.which('iw'):
        code, out, _ = _run_cmd_text(['iw', 'dev'], timeout=5)
        for line in out.splitlines():
            match = re.match(r'\s*Interface\s+(\S+)', line)
            if match and match.group(1) not in names:
                names.append(match.group(1))
    return names


def _iw_width(block):
    widths = [int(value) for value in re.findall(r'channel width:\s*(\d+)\s*MHz', block)]
    widths += [int(value) for value in re.findall(r'channel width:\s*\d+\s*\((\d+)\s*MHz\)', block)]
    return max(widths) if widths else 20


def _parse_iw_scan(out):
    blocks = []
    current = None
    for line in out.splitlines():
        match = re.match(r'^BSS\s+([0-9a-fA-F:]{17})', line)
        if match:
            current = (match.group(1), [])
            blocks.append(current)
            continue
        if current is not None:
            current[1].append(line)
    networks = []
    for bssid, lines in blocks:
        block = '\n'.join(lines)
        ssid_match = re.search(r'^\s*SSID:\s?(.*)$', block, re.M)
        freq_match = re.search(r'^\s*freq:\s*([\d.]+)', block, re.M)
        signal_match = re.search(r'^\s*signal:\s*(-?[\d.]+)\s*dBm', block, re.M)
        chan_match = re.search(r'(?:DS Parameter set:\s*channel|primary channel:)\s*(\d+)', block)
        if not chan_match:
            chan_match = re.search(r'channel\s+(\d+)\s*\(', block)
        security = '开放'
        if 'RSN:' in block:
            security = 'WPA2/WPA3' if 'SAE' in block else 'WPA2'
        elif 'WPA:' in block:
            security = 'WPA'
        networks.append(_wifi_entry(
            ssid_match.group(1).strip() if ssid_match else '',
            bssid,
            signal=float(signal_match.group(1)) if signal_match else None,
            channel=int(chan_match.group(1)) if chan_match else None,
            freq=int(float(freq_match.group(1))) if freq_match else None,
            width=_iw_width(block), security=security))
    return networks


def _iw_wifi_scan(note):
    ifaces = _wifi_ifaces()
    if not ifaces:
        note('未找到无线接口')
        return []
    for iface in ifaces:
        code, out, err = _run_cmd_text(['iw', 'dev', iface, 'scan'], timeout=_WIFI_SCAN_TIMEOUT)
        if code != 0:
            text = (err or out).strip().replace('\n', ' ')
            note(f'iw {iface} 扫描失败: {text[:120]}')
            if 'permitted' in text.lower() or '权限' in text:
                note('iw 扫描需要管理员权限，可“以管理员身份重启”后重试')
            continue
        networks = _parse_iw_scan(out)
        if networks:
            return networks
    return []


def _parse_iwlist_scan(out):
    parts = re.split(r'Cell\s+\d+\s*-\s*Address:\s*([0-9A-Fa-f:]+)', out)
    networks = []
    for index in range(1, len(parts) - 1, 2):
        bssid, block = parts[index], parts[index + 1]
        ssid_match = re.search(r'ESSID:"(.*)"', block)
        freq_match = re.search(r'Frequency:\s*([\d.]+)\s*GHz', block)
        chan_match = re.search(r'\(Channel\s*(\d+)\)', block)
        signal_match = re.search(r'Signal level[=:]\s*(-?\d+)\s*dBm', block)
        percent_match = re.search(r'Signal level[=:]\s*(\d+)\s*/\s*100', block)
        security = '开放'
        if re.search(r'Encryption key:\s*on', block):
            security = 'WPA2' if 'WPA2' in block or '802.11i' in block else 'WPA'
        networks.append(_wifi_entry(
            ssid_match.group(1) if ssid_match else '',
            bssid,
            signal=int(signal_match.group(1)) if signal_match else None,
            percent=int(percent_match.group(1)) if percent_match else None,
            channel=int(chan_match.group(1)) if chan_match else None,
            freq=int(float(freq_match.group(1)) * 1000) if freq_match else None,
            security=security))
    return networks


def _iwlist_wifi_scan(note):
    ifaces = _wifi_ifaces()
    if not ifaces:
        note('未找到无线接口')
        return []
    for iface in ifaces:
        code, out, err = _run_cmd_text(['iwlist', iface, 'scan'], timeout=_WIFI_SCAN_TIMEOUT)
        if code != 0:
            text = (err or out).strip().replace('\n', ' ')
            note(f'iwlist {iface} 扫描失败: {text[:120]}')
            if 'permission' in text.lower() or '权限' in text:
                note('iwlist 扫描需要管理员权限，可“以管理员身份重启”后重试')
            continue
        networks = _parse_iwlist_scan(out)
        if networks:
            return networks
    return []


_WIFI_HT40_5G = (38, 46, 54, 62, 102, 110, 118, 126, 134, 142, 151, 159)
_WIFI_TLDS = ('com', 'cn', 'net', 'org')
_WIFI_SSID_WORDS = ('ssid', 'wifi', 'wi-fi', 'wl', '5g', '2g', 'router', 'hotel', 'guest',
                    'home', 'free')
_NETSH_LABELS = (
    ('auth', ('authentication', 'authentifizierung', 'authentification',
              'autenticaci', 'autentica', '身份验证')),
    ('encrypt', ('encryption', 'verschl', 'chiffrement', 'cifrado', 'criptografia', '加密')),
    ('signal', ('signal', 'segnale', 'segno', 'signalstaerke', 'signaal', 'sinal', '信号')),
    ('band', ('frequenzband', 'banda', 'bande', 'band', '波段', '频带')),
    ('current', ('currentchannel', 'current channel', '当前信道')),
    ('width', ('channelwidth', 'channel width', 'bandwidth', 'width', 'breite',
               '信道宽度', '带宽')),
    ('util', ('channelutilization', 'channel utilization', 'utilisation', 'auslastung',
              'utilizacion', 'utiliza', '利用率')),
    ('channel', ('channel', 'kanal', 'canal', '频道', '信道')),
    ('radio', ('radiotype', 'radio type', 'funktyp', 'radiotyp', '无线电类型')),
    ('stations', ('connectedstations', 'connected stations')),
    ('capacity', ('mediumavailablecapacity', 'availablecapacity', 'kapazitaet', '可用容量')),
    ('rates', ('basicrates', 'otherrates', 'rates', 'raten', 'debit', '速率')),
    ('load', ('bssload', 'bss负载')))
_NETSH_BSS_RE = re.compile(r'BSS(?:ID|\s*ID)\s*\d*\s*:\s*([0-9a-fA-F:]{17})', re.I)
_NETSH_SSID_RE = re.compile(r'SSID\s*\d*\s*:\s*(.*)$', re.I)


def _netsh_pair(line):
    match = re.match(r'\s*([^:]+?)\s*:\s*(.*)$', line)
    if not match:
        return '', ''
    return match.group(1).strip(), match.group(2).strip()


def _netsh_word(text):
    return re.sub(r'[\s\-_.]', '', text or '').lower()


def _netsh_is_asymmetric_label(value):
    value = (value or '').strip()
    head = re.split(r'[A-Za-z0-9]', value, 1)[0]
    return bool(head) and len(head) < len(value) and bool(re.search('[^\\x00-\\x7f]', head))


def _netsh_localized_value(value):
    value = (value or '').strip()
    if _netsh_is_asymmetric_label(value):
        return re.sub(r'^[^A-Za-z0-9]*[A-Za-z0-9]+', '', value).strip()
    return value


def _netsh_label(raw_key):
    key = _netsh_word(raw_key)
    if not key:
        return ''
    if 'utiliz' in key or '\u5229\u7528\u7387' in key:
        return 'util'
    for name, prefixes in _NETSH_LABELS:
        for prefix in prefixes:
            if key == prefix:
                return name
    if _netsh_is_asymmetric_label(raw_key):
        for name, prefixes in _NETSH_LABELS:
            for prefix in prefixes:
                if _netsh_word(prefix) in key:
                    return name
    for name, prefixes in _NETSH_LABELS:
        for prefix in prefixes:
            if key.startswith(prefix):
                return name
    if re.search('[^\\x00-\\x7f]', key):
        for name, prefixes in _NETSH_LABELS:
            for prefix in prefixes:
                if _netsh_word(prefix) in key:
                    return name
        return 'label'
    return ''


def _netsh_ssid_line(line):
    match = _NETSH_SSID_RE.match(line)
    if match:
        return match.group(1).strip()
    match = re.match(r'\s*([^\s:][^:]*?)\s*:\s*(\S.*)$', line)
    if not match:
        return None
    label = match.group(1).strip().lower()
    value = match.group(2).strip()
    if not label or any(char in label for char in '()[]/=,%#'):
        return None
    if len(label) > 12 or len(value) > 32:
        return None
    if any(ord(char) > 127 for char in value) or value.count(' ') > 3:
        return None
    words = re.findall(r'[a-z0-9]+', label)
    if not words:
        return None
    joined = ''.join(words)
    if joined.isalpha() and len(words) == 1 and len(joined) <= 3:
        if joined in _WIFI_SSID_WORDS or joined in _WIFI_TLDS or len(joined) == 1:
            return value
    if re.search(r'(?:^|[\s\-_.\d])(?:wi-?fi|5g|2\.4|ssid)(?:$|[\s\-_.\d])', label):
        return value
    return None


def _netsh_header_lines(lines):
    for index, line in enumerate(lines[:12]):
        if _NETSH_SSID_RE.match(line):
            return index
        if _NETSH_BSS_RE.search(line):
            return index
        raw_key, _ = _netsh_pair(line)
        if raw_key and not _NETSH_SSID_RE.match(line) and not re.search(r'\d\s*$', raw_key):
            if _netsh_word(raw_key).startswith(('interface', 'name', 'schnittstelle')):
                return index
    return 0


def _decode_netsh(data):
    if isinstance(data, str):
        return data
    if not data:
        return ''
    blobs = [data]
    if len(data) > 8 and data.count(b'\x00') * 4 >= len(data):
        for encoding in ('utf-16-le', 'utf-16-be'):
            try:
                candidate = data.decode(encoding)
            except (UnicodeError, LookupError):
                continue
            if 'SSID' in candidate or 'GHz' in candidate:
                blobs.insert(0, candidate.encode('utf-8'))
                break
    for blob in blobs:
        for encoding in ('utf-8-sig', 'utf-8', sys.getfilesystemencoding(), 'cp936',
                         'gb18030', 'cp437'):
            try:
                return blob.decode(encoding)
            except (UnicodeError, LookupError, TypeError):
                continue
    return data.decode('utf-8', errors='replace')


def _decode_console(data):
    if isinstance(data, str):
        return data
    if not data:
        return ''
    return _decode_netsh(data)


def _netsh_normalize(out):
    lines = [line.rstrip() for line in (out or '').splitlines()]
    head = _netsh_header_lines(lines)
    body = '\n'.join(lines[head:])
    body = re.sub(r'(?im)^[^\r\n:]*\d[^\r\n:]*\u4e2a[^\r\n:]*\u7f51\u7edc[^\r\n]*$', '', body)
    previous = None
    while previous != body:
        previous = body
        body = _NETSH_NESTED_RE.sub(lambda match: match.group(1) + ': ', body)
    return body


def _netsh_pair(line):
    match = re.match(r'\s*([^:]+?)\s*:\s*(.*)$', line)
    if not match:
        return '', ''
    return match.group(1).strip(), match.group(2).strip()


def _netsh_bss_field_line(line):
    raw_key, value = _netsh_pair(line)
    if not raw_key or not value:
        return False
    key = _netsh_word(raw_key)
    if key.startswith('bssid'):
        return False
    return bool(_NETSH_PARENT_RE.match(key))


def _netsh_key_for(line):
    raw_key = _netsh_pair(line)[0].strip()
    label = _netsh_label(raw_key)
    if label:
        return label
    stripped = _NETSH_PARENT_RE.sub('', raw_key).strip()
    if stripped and stripped != raw_key:
        return _netsh_label(stripped)
    return ''


_NETSH_PARENT_RE = re.compile(
    r'^(?:(?:bss|load|traffic|util)[a-z]*(?:\\d+)?)[\\s\\-\\u2013]*', re.I)
_NETSH_NESTED_RE = re.compile(
    r'(?m)^(\s{0,7}[^\s:][^:]*?)\s*$(?=\r?\n\s{8,}[^\s:][^:]*?\s*:\s*\S)')


def _netsh_bss_center(band, channel, width):
    if band != _WIFI_BAND_5 or not channel or width <= 20:
        return _wifi_freq_for(channel, band)
    second = channel + 4 if channel in _WIFI_HT40_5G else channel - 4
    partner = _wifi_freq_for(second)
    if _wifi_band(partner) != _WIFI_BAND_5:
        return _wifi_freq_for(channel, band)
    return partner


def _netsh_band(freq, band_text=''):
    band = _wifi_band(freq)
    if band:
        return band
    if band_text:
        value = band_text.replace(' ', '').lower()
        if value.startswith('2.4'):
            return _WIFI_BAND_24
        if value.startswith('5'):
            return _WIFI_BAND_5
        if value.startswith('6'):
            return _WIFI_BAND_6
    return ''


def _netsh_localized_value(value):
    value = (value or '').strip()
    head = re.split(r'[A-Za-z0-9]', value, 1)[0]
    if head and re.search(r'[\u4e00-\u9fff]', head) and len(head) < len(value):
        return value[len(head):].strip()
    return value


def _netsh_channel_values(value):
    tokens = re.findall(r'\d+', value or '')
    return [int(token) for token in tokens if 0 < int(token) <= 233]


def _parse_netsh(out, in_use_bssids=()):
    networks = []
    ssid = ''
    auth = ''
    encrypt = ''
    bssid = ''
    fields = {}
    used = {_wifi_mac(value) for value in in_use_bssids if value}

    def flush():
        if not bssid:
            return
        channel = 0
        for field in ('current', 'channel', 'fallback_channel'):
            channels = _netsh_channel_values(fields.get(field, ''))
            if channels:
                channel = channels[0]
                break
        width = 20
        match = re.search(r'(\d+)\s*MHz', fields.get('width', ''), re.I)
        if match:
            width = int(match.group(1))
        percent = None
        match = re.search(r'(\d+)', fields.get('signal', ''))
        if match:
            percent = int(match.group(1))
        band = _netsh_band(0, fields.get('band', ''))
        freq = _netsh_bss_center(band, channel, width)
        band = _netsh_band(freq, fields.get('band', ''))
        security = ' / '.join(value for value in (auth, encrypt)
                              if value and value not in ('无', 'None', 'none', '--'))
        if not security or '开放' in security or 'Open' in security:
            security = '开放'
        networks.append(_wifi_entry(
            ssid or '(隐藏)', bssid, percent=percent, channel=channel,
            freq=freq, width=width, security=security,
            in_use=_wifi_mac(bssid) in used))

    for raw in _netsh_normalize(out).splitlines():
        line = raw.strip()
        if not line:
            continue
        ssid_value = _netsh_ssid_line(line)
        if ssid_value is not None:
            flush()
            ssid = ssid_value
            auth = ''
            encrypt = ''
            bssid = ''
            fields = {}
            continue
        match = _NETSH_BSS_RE.match(line)
        if match:
            flush()
            bssid = match.group(1)
            fields = {}
            continue
        match = re.match(r'([^:]+?)\s*:\s*(.*)$', line)
        if not match:
            continue
        raw_key = match.group(1).strip()
        value = match.group(2).strip()
        if _netsh_bss_field_line(line):
            continue
        label = _netsh_key_for(line)
        if label == 'auth':
            auth = value
        elif label == 'encrypt':
            encrypt = value
        elif not bssid:
            continue
        elif label == 'signal':
            fields['signal'] = value
        elif label == 'band':
            fields['band'] = value
        elif label == 'channel':
            if _netsh_channel_values(value):
                fields['channel'] = value
        elif label == 'current':
            if _netsh_channel_values(value):
                fields['current'] = value
        elif label == 'width':
            fields['width'] = value
        elif label == 'label':
            if _wifi_band(value) or re.search(r'GHz', value, re.I):
                fields.setdefault('band', value)
            elif _netsh_channel_values(value) and not re.search(r'[A-Za-z]', value):
                if re.search(r'幅|宽|width|MHz', raw_key, re.I) and re.search(r'MHz', value, re.I):
                    fields['width'] = value
                else:
                    fields.setdefault('fallback_channel', value)
    flush()
    return networks


def _netsh_interfaces(out=None):
    if out is None:
        code, out, _ = _run_cmd_text(['netsh', 'wlan', 'show', 'networks'], timeout=10)
        if code != 0:
            return []
    names = []
    for index, line in enumerate((out or '').splitlines()):
        if index > 16:
            break
        raw_key, value = _netsh_pair(line)
        key = _netsh_word(raw_key)
        if not key or re.search(r'\d\s*$', raw_key):
            continue
        if not key.startswith(('interface', 'name', 'schnittstelle')):
            continue
        value = value.strip()
        if value and value not in names:
            names.append(value)
    return names


def _netsh_in_use_bssids():
    code, out, _ = _run_cmd_text(['netsh', 'wlan', 'show', 'interfaces'], timeout=10)
    if code != 0:
        return [], []
    names = []
    bssids = []
    for raw in _netsh_normalize(out).splitlines():
        line = raw.strip()
        match = re.match(r'(?:Name|名称)\s*:\s*(.*)$', line, re.I)
        if match and match.group(1).strip():
            value = _netsh_localized_value(match.group(1).strip())
            if value and value not in names:
                names.append(value)
            continue
        match = re.match(r'BSSID\s*:\s*([0-9a-fA-F:]{17})', line, re.I)
        if match:
            bssids.append(match.group(1))
    return names, bssids


def _windows_wifi_scan(note=None, interface=None):
    names, bssids = _netsh_in_use_bssids()
    if interface is None and names:
        interface = names[0]
    cmds = []
    if interface:
        cmds.append(['netsh', 'wlan', 'show', 'networks', 'mode=bssid', 'interface=' + interface])
    cmds.append(['netsh', 'wlan', 'show', 'networks', 'mode=bssid'])
    networks = []
    errors = []
    last_out = ''
    for cmd in cmds:
        code, out, err = _run_cmd_text(cmd)
        if code != 0:
            errors.append((err or out).strip() or f'netsh 退出码 {code}')
            if note:
                note(f"netsh 扫描失败: {errors[-1]}")
            continue
        last_out = out
        found = _parse_netsh(out, bssids)
        if found and not networks:
            networks = found
            if interface:
                break
    if not networks and errors:
        raise RuntimeError(errors[0])
    return networks, _netsh_interfaces(last_out)


def _linux_wifi_scan(note):
    tools = [name for name in ('nmcli', 'iw', 'iwlist') if shutil.which(name)]
    if not tools:
        raise RuntimeError('未找到 nmcli、iw 或 iwlist，无法扫描 WiFi')
    if 'nmcli' in tools:
        try:
            networks = _nmcli_wifi_scan()
            if networks:
                note(f'nmcli 扫描到 {len(networks)} 个网络')
                return networks
            note('nmcli 未返回网络')
        except Exception as e:
            note(f'nmcli 扫描失败: {e}')
    if 'iw' in tools:
        networks = _iw_wifi_scan(note)
        if networks:
            note(f'iw 扫描到 {len(networks)} 个网络')
            return networks
    if 'iwlist' in tools:
        networks = _iwlist_wifi_scan(note)
        if networks:
            note(f'iwlist 扫描到 {len(networks)} 个网络')
            return networks
    return []


def has_wifi_hardware():
    if sys_type == 'Windows':
        return True
    return bool(_wifi_ifaces())


def _windows_wifi_networks(note):
    names, _ = _netsh_in_use_bssids()
    errors = []
    try:
        networks, interfaces = _windows_wifi_scan(note)
    except Exception as e:
        networks, interfaces = [], []
        errors.append(str(e))
    if networks:
        used = interfaces or names
        if used and note:
            note(f'使用无线接口 {used[0]} 扫描到 {len(networks)} 个网络')
        return networks
    for name in interfaces or names:
        try:
            networks, _ = _windows_wifi_scan(note, name)
        except Exception as e:
            errors.append(str(e))
            continue
        if networks:
            if note:
                note(f'使用无线接口 {name} 扫描到 {len(networks)} 个网络')
            return networks
    if errors and not interfaces and not names:
        raise RuntimeError(errors[0])
    return []


def wifi_scan(log=None):
    notes = []

    def note(text):
        notes.append(text)
        if log:
            log(text)

    if sys_type == 'Windows':
        networks = _windows_wifi_networks(note)
    else:
        networks = _linux_wifi_scan(note)
    result = _finalize_wifi(networks)
    if result:
        count_24 = sum(1 for net in result if net.get('band') == _WIFI_BAND_24)
        count_5 = sum(1 for net in result if net.get('band') == _WIFI_BAND_5)
        count_6 = sum(1 for net in result if net.get('band') == _WIFI_BAND_6)
        summary = f"共发现 {len(result)} 个 WiFi（2.4 GHz {count_24}，5 GHz {count_5}"
        if count_6:
            summary += f"，6 GHz {count_6}"
        note(summary + "）")
        missing = sum(1 for net in result if not net.get('channel'))
        if missing:
            note(f"{missing} 个网络未返回信道信息")
        if count_6:
            note('6 GHz 网络仅显示在列表中，未绘制信道图')
    else:
        note('未扫描到 WiFi 网络，确认无线网卡已启用且靠近路由器')
    return result, notes


# ==================== 公共控件 ====================

class _ThinBar(wx.Panel):
    def __init__(self, parent, width=170, height=8):
        super().__init__(parent, size=(width, height))
        self._ratio = 0.0
        self.SetMinSize((width, height))
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.Bind(wx.EVT_PAINT, self._on_paint)

    def SetRatio(self, ratio):
        ratio = max(0.0, min(1.0, float(ratio)))
        if abs(ratio - self._ratio) < 0.001:
            return
        self._ratio = ratio
        self.Refresh()

    def _on_paint(self, event):
        dc = wx.AutoBufferedPaintDC(self)
        dc.SetBackground(wx.Brush(self.GetParent().GetBackgroundColour()))
        dc.Clear()
        w, h = self.GetClientSize()
        if w <= 2 or h <= 2:
            return
        track = wx.Colour(214, 218, 224)
        fill = wx.Colour(78, 126, 184)
        radius = h // 2
        dc.SetPen(wx.Pen(track, 0))
        dc.SetBrush(wx.Brush(track))
        dc.DrawRoundedRectangle(0, 0, w, h, radius)
        filled = int(w * self._ratio)
        if filled > 1:
            dc.SetBrush(wx.Brush(fill))
            dc.DrawRoundedRectangle(0, 0, filled, h, radius)


class _ScanPanel(wx.Panel):
    ROW_LIMIT = 20000
    KEY_FIELDS = 1
    EXPORT_NAME = "scan_result.csv"

    def __init__(self, parent):
        super().__init__(parent)
        self.stopping = threading.Event()
        self.total = 0
        self.done = 0
        self.found = 0
        self.start_ts = 0.0
        self._pending = []
        self._row_index = {}
        self.running = False
        self._flush_scheduled = False
        self._list_ctrl = None
        self._flush_timer = None
        self._stop_watch = None
        self.log_text = None

    def _font(self):
        return self.GetFont()

    def _icon_btn(self, icon_name, fallback, tip):
        path = os.path.join('icons', icon_name)
        if os.path.exists(path):
            try:
                btn = wx.BitmapButton(self, bitmap=wx.Bitmap(path))
                btn.SetToolTip(tip)
                return btn
            except Exception:
                pass
        btn = wx.Button(self, label=fallback, size=(56, -1))
        btn.SetToolTip(tip)
        return btn

    def _more_btn(self):
        path = os.path.join('icons', 'more.png')
        if os.path.exists(path):
            try:
                btn = wx.BitmapButton(self, bitmap=wx.Bitmap(path))
                btn.SetToolTip("更多")
                return btn
            except Exception:
                pass
        btn = wx.Button(self, label="...", size=(44, -1))
        btn.SetToolTip("更多")
        return btn

    def _menu_item(self, menu, label, handler):
        item = menu.Append(wx.ID_ANY, label)
        self.Bind(wx.EVT_MENU, handler, item)
        return item

    def _toolbar(self, vbox):
        row = wx.BoxSizer(wx.HORIZONTAL)
        vbox.Add(row, 0, wx.EXPAND | wx.ALL, 8)
        return row

    def _section(self, vbox, title):
        header = wx.Button(self, label=f"▸ {title}", style=wx.BORDER_NONE)
        header.SetFont(self._font())
        body = wx.Panel(self)
        row = wx.BoxSizer(wx.HORIZONTAL)
        body.SetSizer(row)
        vbox.Add(header, 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)
        vbox.Add(body, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)
        body.Hide()

        def toggle(event):
            shown = not body.IsShown()
            body.Show(shown)
            header.SetLabel(("▾ " if shown else "▸ ") + title)
            self.Layout()

        header.Bind(wx.EVT_BUTTON, toggle)
        self._sections = getattr(self, '_sections', {})
        self._sections[title] = (header, body, toggle)
        return body, row

    def _label(self, parent, text):
        lbl = wx.StaticText(parent, label=text)
        lbl.SetFont(self._font())
        return lbl

    def _log_pane(self, vbox):
        body, row = self._section(vbox, "日志")
        row.SetOrientation(wx.VERTICAL)
        self.log_text = wx.TextCtrl(body, style=wx.TE_MULTILINE | wx.TE_READONLY)
        self.log_text.SetFont(self._font())
        self.log_text.SetMinSize((-1, 110))
        row.Add(self.log_text, 1, wx.EXPAND | wx.BOTTOM, 4)
        return body

    def _status_row(self, vbox):
        row = wx.BoxSizer(wx.HORIZONTAL)
        self.status = self._label(self, "就绪")
        row.Add(self.status, 1, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 8)
        self.progress = _ThinBar(self)
        row.Add(self.progress, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        vbox.Add(row, 0, wx.EXPAND | wx.TOP | wx.BOTTOM, 4)

    def log(self, text):
        wx.CallAfter(self._append_log, text)

    def _append_log(self, text):
        if not self.log_text:
            return
        self.log_text.Freeze()
        try:
            lines = self.log_text.GetNumberOfLines()
            if lines > 500:
                self.log_text.Remove(0, self.log_text.GetLineLength(0) + 1)
            self.log_text.AppendText(f"[{time.strftime('%H:%M:%S')}] {text}\n")
        finally:
            self.log_text.Thaw()

    def _start_flusher(self, interval):
        def tick():
            if getattr(self, '_flush_timer', None) is None:
                return
            self._progress_update(self.done, self.total, self.found)
            self._flush_rows()
            self._flush_timer.Start(int(interval * 1000), oneShot=True)
        if getattr(self, '_flush_timer', None) is None:
            self._flush_timer = wx.Timer(self)
            self.Bind(wx.EVT_TIMER, lambda event: tick(), self._flush_timer)
        tick()

    def _stop_flusher(self):
        timer = getattr(self, '_flush_timer', None)
        if timer is not None:
            timer.Stop()

    def _progress_update(self, done, total, found, final=False):
        self.progress.SetRatio(done / total if total else 0)
        if final:
            self.status.SetLabel(f"完成 {done}/{total} · {found} 项")
            return
        elapsed = time.time() - self.start_ts
        self.status.SetLabel(f"{done}/{total} · {found} 项 · {elapsed:.1f} 秒")

    def _reset_progress(self, total):
        self.total = total
        self.done = 0
        self.found = 0
        self.start_ts = time.time()
        self.progress.SetRatio(0)
        self.status.SetLabel(f"准备 {total} 项")

    def _set_running(self, running):
        self.running = running
        self.start_btn.Enable(not running)
        self.stop_btn.Enable(running)
        self.GetParent().Freeze()
        try:
            self.Layout()
        finally:
            self.GetParent().Thaw()

    def _on_start(self, event):
        if self._stop_watch is not None:
            self._stop_watch.Stop()
        self.stopping.clear()
        self._reset_progress(0)
        self._progress_update(0, 0, 0)
        self._set_running(True)
        try:
            self._run()
        except Exception as e:
            logging.error(f"扫描启动失败: {e}")
            self.log(f"扫描启动失败: {e}")
            self._set_running(False)

    def _on_stop(self, event):
        if not self.stopping.is_set():
            self.log("已请求停止")
        self.stopping.set()
        self._stop_flusher()
        if not self.start_btn.IsEnabled():
            self.status.SetLabel("正在停止...")
            self._stop_watch = wx.Timer(self)
            self.Bind(wx.EVT_TIMER, self._check_stopped, self._stop_watch)
            self._stop_watch.Start(200)

    def _check_stopped(self, event):
        if self.running:
            return
        self._stop_watch.Stop()
        self._set_running(False)
        self._stop_flusher()
        self._flush_rows()
        self.progress.SetRatio(self.done / self.total if self.total else 0)
        self._stop_summary()

    def _stop_summary(self):
        self.status.SetLabel(f"已停止 · {self.done}/{self.total}")

    def auto_start(self):
        if self.running:
            return
        self._on_start(None)

    def _build_list(self, sizer, extra_style=0):
        self._list_ctrl = wx.ListCtrl(self, style=wx.LC_REPORT | extra_style)
        self._list_ctrl.SetFont(self._font())
        sizer.Add(self._list_ctrl, 1, wx.ALL | wx.EXPAND, 10)

    def _list_clear(self):
        self._pending.clear()
        self._row_index.clear()
        self._list_ctrl.DeleteAllItems()

    def _flush_rows(self):
        self._flush_scheduled = False
        if not self._pending or not self._list_ctrl:
            return
        rows, self._pending = self._pending, []
        self._list_ctrl.Freeze()
        try:
            for row in rows:
                if self.KEY_FIELDS > 1:
                    key = ':'.join(str(row[i]) for i in range(self.KEY_FIELDS))
                else:
                    key = str(row[0])
                index = self._row_index.get(key)
                if index is None:
                    index = self._list_ctrl.GetItemCount()
                    if index >= self.ROW_LIMIT:
                        continue
                    self._list_ctrl.InsertItem(index, str(row[0]))
                    self._row_index[key] = index
                for col, value in enumerate(row[1:], start=1):
                    self._list_ctrl.SetItem(index, col, str(value))
        finally:
            self._list_ctrl.Thaw()

    def _queue_rows(self, rows):
        if not rows:
            return
        if len(self._pending) > 2000:
            self._flush_rows()
        self._pending.extend(rows)
        if not self._flush_scheduled:
            self._flush_scheduled = True
            wx.CallAfter(self._flush_rows)

    def _queue_now(self, rows):
        if rows:
            wx.CallAfter(self._queue_rows, rows)

    def _sync(self, done=None, found=None, rows=None):
        if done is not None:
            self.done = done
        if found is not None:
            self.found = found
        if rows:
            wx.CallAfter(self._queue_rows, rows)

    def _finish(self, message, detail=None):
        elapsed = time.time() - self.start_ts
        wx.CallAfter(self._finish_ui, message, detail, elapsed)

    def _finish_ui(self, message, detail, elapsed):
        self._stop_flusher()
        final_done = self.done if self.stopping.is_set() else self.total
        self.progress.SetRatio(final_done / self.total if self.total else 0)
        self.status.SetLabel(f"{message} · {elapsed:.1f} 秒")
        self._flush_rows()
        self._set_running(False)
        if detail:
            self.log(detail)

    def _on_copy(self, event):
        row = self._list_ctrl.GetFirstSelected()
        if row < 0:
            return
        values = [self._list_ctrl.GetItemText(row, c) for c in range(self._list_ctrl.GetColumnCount())]
        text = '\t'.join(values)
        if wx.TheClipboard.Open():
            wx.TheClipboard.SetData(wx.TextDataObject(text))
            wx.TheClipboard.Close()
            self.status.SetLabel("已复制")

    def _on_clear(self, event):
        self._list_clear()
        self.progress.SetRatio(0)
        self.status.SetLabel("已清空")

    def _all_ips(self):
        return [self._list_ctrl.GetItemText(i, 0) for i in range(self._list_ctrl.GetItemCount())]

    def _selection_ips(self):
        ips = []
        row = self._list_ctrl.GetFirstSelected()
        while row >= 0:
            ips.append(self._list_ctrl.GetItemText(row, 0))
            row = self._list_ctrl.GetNextSelected(row)
        return ips

    def _unique_ips(self, ips):
        return sorted(set(ips), key=_sort_ip)

    def _on_export(self, event):
        if self._list_ctrl.GetItemCount() == 0:
            self.log("没有可导出的结果")
            return
        dlg = wx.FileDialog(self, "导出结果", wildcard="CSV 文件 (*.csv)|*.csv",
                            defaultFile=self.EXPORT_NAME, style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT)
        if dlg.ShowModal() != wx.ID_OK:
            dlg.Destroy()
            return
        path = dlg.GetPath()
        dlg.Destroy()
        header = [self._list_ctrl.GetColumn(c).GetText() for c in range(self._list_ctrl.GetColumnCount())]
        rows = []
        for i in range(self._list_ctrl.GetItemCount()):
            rows.append([self._list_ctrl.GetItemText(i, c) for c in range(self._list_ctrl.GetColumnCount())])
        try:
            _write_csv(path, header, rows)
            self.log(f"已导出 {len(rows)} 条结果到 {path}")
        except Exception as e:
            logging.error(f"导出失败: {e}")
            wx.MessageBox(f"导出失败: {e}", "错误", wx.OK | wx.ICON_ERROR, self)


# ==================== 信道图表 ====================

class WifiChart(wx.Panel):
    Y_TOP = -10
    Y_BOTTOM = -100
    PLOT_TOP = 32
    PLOT_BOTTOM_PAD = 38
    GAP = 22
    LEFT = 26
    RIGHT = 14
    AXIS_LABEL_W = 32

    def __init__(self, parent):
        super().__init__(parent)
        self._networks = []
        self._hits = []
        self._selected = None
        self._hover_net = None
        self._hover_x = 0
        self._hover_y = 0
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.SetBackgroundColour(wx.Colour(255, 255, 255))
        self.SetMinSize((-1, 230))
        self.Bind(wx.EVT_PAINT, self._on_paint)
        self.Bind(wx.EVT_SIZE, self._on_size)
        self.Bind(wx.EVT_MOTION, self._on_motion)
        self.Bind(wx.EVT_LEAVE_WINDOW, self._on_leave)

    def SetNetworks(self, networks):
        self._networks = list(networks or [])
        self._hits = []
        self._selected = None
        self._hover_net = None
        self.Refresh()

    def SetSelected(self, net):
        if net is self._selected:
            return
        self._selected = net
        self._hover_net = None
        self.Refresh()

    def _on_size(self, event):
        self.Refresh()
        event.Skip()

    def _on_motion(self, event):
        position = event.GetPosition()
        hit = None
        for x0, y0, x1, y1, net in reversed(self._hits):
            if x0 <= position.x <= x1 and y0 <= position.y <= y1:
                hit = net
                break
        moved = abs(position.x - self._hover_x) + abs(position.y - self._hover_y)
        if hit is not self._hover_net or (hit is not None and moved > 6):
            self._hover_net = hit
            self._hover_x = position.x
            self._hover_y = position.y
            self.Refresh()
        event.Skip()

    def _on_leave(self, event):
        if self._hover_net is not None:
            self._hover_net = None
            self.Refresh()
        event.Skip()

    def _font(self, size, bold=False):
        font = wx.Font(self.GetFont())
        font.SetPointSize(size)
        font.SetWeight(wx.FONTWEIGHT_BOLD if bold else wx.FONTWEIGHT_NORMAL)
        return font

    def _on_paint(self, event):
        dc = wx.AutoBufferedPaintDC(self)
        dc.SetBackground(wx.Brush(self.GetBackgroundColour()))
        dc.Clear()
        gc = wx.GraphicsContext.Create(dc)
        if gc is None:
            return
        width, height = self.GetClientSize()
        self._render(gc, width, height)

    def _render(self, gc, width, height):
        self._hits = []
        if gc is None or width < 160 or height < 100:
            return
        top = self.PLOT_TOP
        bottom = max(top + 40, height - self.PLOT_BOTTOM_PAD)
        usable = width - self.LEFT - self.RIGHT - self.GAP
        left_span = usable * 0.32
        right_span = usable - left_span
        left_plot_w = left_span - self.AXIS_LABEL_W
        right_plot_w = right_span - self.AXIS_LABEL_W
        if left_plot_w < 60 or right_plot_w < 60:
            return
        left_chart = self.LEFT
        right_chart = self.LEFT + left_span + self.GAP
        left_plot = left_chart + self.AXIS_LABEL_W
        right_plot = right_chart + self.AXIS_LABEL_W
        tick_font = self._font(8)
        title_font = self._font(10, True)
        axis_font = self._font(8)

        self._draw_axes(gc, left_chart, left_plot, left_plot_w, top, bottom,
                        _WIFI_BAND_24, tick_font, title_font, axis_font)
        self._draw_axes(gc, right_chart, right_plot, right_plot_w, top, bottom,
                        _WIFI_BAND_5, tick_font, title_font, axis_font)
        self._draw_shapes(gc, left_plot, left_plot_w, top, bottom, _WIFI_BAND_24)
        self._draw_shapes(gc, right_plot, right_plot_w, top, bottom, _WIFI_BAND_5)
        self._draw_dbm(gc, (top + bottom) / 2.0, axis_font)
        if self._selected is not None:
            gc.SetFont(self._font(8), wx.Colour(160, 165, 175))
            text = '仅显示选中网络'
            tw, th = gc.GetTextExtent(text)
            gc.DrawText(text, width - self.RIGHT - tw, 6)
        if self._selected is not None and self._selected.get('band') == _WIFI_BAND_6:
            gc.SetFont(self._font(10), wx.Colour(160, 165, 175))
            text = '6 GHz 网络仅在列表中显示'
            tw, th = gc.GetTextExtent(text)
            gc.DrawText(text, (width - tw) / 2.0, (top + bottom) / 2.0 - th / 2.0)
        elif not self._networks:
            gc.SetFont(self._font(10), wx.Colour(160, 165, 175))
            text = '扫描后在此显示 WiFi 信道占用'
            tw, th = gc.GetTextExtent(text)
            gc.DrawText(text, (width - tw) / 2.0, (top + bottom) / 2.0 - th / 2.0)
        if self._hover_net is not None:
            self._draw_tooltip(gc, width, height)

    def _draw_tooltip(self, gc, width, height):
        net = self._hover_net
        title = str(net.get('ssid') or '(隐藏)')
        detail = (f"{net.get('signal')} dBm · 信道 {net.get('channel')} · "
                  f"{net.get('band')} · {net.get('width')} MHz")
        title_font = self._font(9, True)
        detail_font = self._font(8)
        padding = 8
        gap = 2
        gc.SetFont(title_font, wx.Colour(255, 255, 255))
        title_w, title_h = gc.GetTextExtent(title)
        gc.SetFont(detail_font, wx.Colour(220, 224, 230))
        detail_w, detail_h = gc.GetTextExtent(detail)
        box_w = max(title_w, detail_w) + padding * 2
        box_h = title_h + detail_h + gap + padding * 2
        max_x = max(4.0, width - box_w - 4)
        x = min(max(self._hover_x + 14, 4.0), max_x)
        y = self._hover_y - box_h - 12
        if y < 4:
            y = self._hover_y + 18
        max_y = max(4.0, height - box_h - 4)
        y = min(max(y, 4.0), max_y)
        gc.SetBrush(wx.Brush(wx.Colour(43, 49, 58, 238)))
        gc.SetPen(wx.Pen(wx.Colour(43, 49, 58, 238), 1))
        path = gc.CreatePath()
        path.AddRoundedRectangle(x, y, box_w, box_h, 6)
        gc.DrawPath(path)
        gc.SetFont(title_font, wx.Colour(255, 255, 255))
        gc.DrawText(title, x + padding, y + padding)
        gc.SetFont(detail_font, wx.Colour(220, 224, 230))
        gc.DrawText(detail, x + padding, y + padding + title_h + gap)

    def _y_for(self, dbm, top, bottom):
        ratio = (self.Y_TOP - dbm) / float(self.Y_TOP - self.Y_BOTTOM)
        return top + ratio * (bottom - top)

    def _draw_axes(self, gc, chart_left, plot_left, plot_w, top, bottom,
                   band, tick_font, title_font, axis_font):
        grid_pen = wx.Pen(wx.Colour(236, 238, 242), 1)
        label_colour = wx.Colour(120, 126, 136)
        gc.SetFont(title_font, wx.Colour(70, 75, 85))
        gc.DrawText('2.4 GHz' if band == _WIFI_BAND_24 else '5 GHz', chart_left, 4)
        for value in range(self.Y_TOP, self.Y_BOTTOM - 1, -10):
            y = self._y_for(value, top, bottom)
            gc.SetPen(grid_pen)
            gc.StrokeLine(plot_left, y, plot_left + plot_w, y)
            text = str(value)
            gc.SetFont(tick_font, label_colour)
            tw, th = gc.GetTextExtent(text)
            gc.DrawText(text, plot_left - 6 - tw, y - th / 2.0)
        if band == _WIFI_BAND_24:
            ticks = [(channel, plot_left + (channel / 14.0) * plot_w)
                     for channel in range(0, 15)]
        else:
            ticks = []
            count = len(_WIFI_5G_TICKS)
            for index, label in enumerate(_WIFI_5G_TICKS):
                x = plot_left + (index / float(count - 1)) * plot_w
                ticks.append((label, x))
        for label, x in ticks:
            gc.SetPen(grid_pen)
            gc.StrokeLine(x, top, x, bottom)
            text = str(label)
            gc.SetFont(tick_font, label_colour)
            tw, th = gc.GetTextExtent(text)
            text_x = min(max(x - tw / 2.0, plot_left), plot_left + plot_w - tw)
            gc.DrawText(text, text_x, bottom + 4)
        gc.SetFont(axis_font, label_colour)
        text = '信道'
        tw, th = gc.GetTextExtent(text)
        gc.DrawText(text, plot_left + (plot_w - tw) / 2.0, bottom + 20)

    def _draw_shapes(self, gc, plot_left, plot_w, top, bottom, band):
        items = [net for net in self._networks if net.get('band') == band]
        if self._selected is not None:
            items = [net for net in items if net is self._selected]
        shapes = []
        for net in items:
            if band == _WIFI_BAND_24:
                channel = net.get('channel') or 0
                center = plot_left + (channel / 14.0) * plot_w
                span = (net.get('width') or 20) / 5.0 / 14.0 * plot_w
                x0 = max(plot_left, center - span / 2.0)
                x1 = min(plot_left + plot_w, center + span / 2.0)
            else:
                freq = net.get('freq') or 0
                if not freq:
                    continue
                half = (net.get('width') or 20) / 2.0
                center = self._x5(freq, plot_left, plot_w)
                x0 = max(plot_left, self._x5(freq - half, plot_left, plot_w))
                x1 = min(plot_left + plot_w, self._x5(freq + half, plot_left, plot_w))
            if x1 - x0 < 2:
                x0 = max(plot_left, center - 1)
                x1 = min(plot_left + plot_w, center + 1)
            if x1 - x0 < 1:
                continue
            signal = max(self.Y_BOTTOM, min(self.Y_TOP, net.get('signal', self.Y_BOTTOM)))
            y_top = self._y_for(signal, top, bottom)
            if bottom - y_top < 3:
                continue
            area = (x1 - x0) * (bottom - y_top)
            shapes.append((area, net, x0, x1, y_top))

        def layer(item):
            area, net, _, _, _ = item
            if net is self._selected:
                return 2, -area
            if net.get('in_use'):
                return 1, -area
            return 0, -area

        shapes.sort(key=layer)
        for area, net, x0, x1, y_top in shapes:
            radius = min(8.0, (x1 - x0) / 3.0, (bottom - y_top) / 2.0)
            colour = net.get('color') or _WIFI_COLORS[0]
            path = gc.CreatePath()
            path.AddRoundedRectangle(x0, y_top, x1 - x0, bottom - y_top, radius)
            alpha = 64 if net is self._selected else 46
            gc.SetBrush(wx.Brush(wx.Colour(colour[0], colour[1], colour[2], alpha)))
            width = 2 if net.get('in_use') or net is self._selected else 1
            gc.SetPen(wx.Pen(wx.Colour(colour[0], colour[1], colour[2], 220), width))
            gc.DrawPath(path)
            self._hits.append((x0, y_top, x1, bottom, net))

    def _x5(self, freq, plot_left, plot_w):
        anchors = _WIFI_5G_ANCHORS
        count = len(anchors)
        if freq <= anchors[0][0]:
            return plot_left
        for index in range(1, count):
            left_freq, _ = anchors[index - 1]
            right_freq, _ = anchors[index]
            if freq <= right_freq:
                left_x = plot_left + ((index - 1) / float(count - 1)) * plot_w
                right_x = plot_left + (index / float(count - 1)) * plot_w
                ratio = (freq - left_freq) / float(right_freq - left_freq)
                return left_x + ratio * (right_x - left_x)
        return plot_left + plot_w

    def _draw_dbm(self, gc, center_y, font):
        gc.SetFont(font, wx.Colour(120, 126, 136))
        gc.PushState()
        try:
            gc.Translate(12, center_y)
            gc.Rotate(-math.pi / 2)
            text = 'dBm'
            tw, th = gc.GetTextExtent(text)
            gc.DrawText(text, -tw / 2.0, -th / 2.0)
        finally:
            gc.PopState()


# ==================== 主机发现 ====================

class HostDiscoveryPanel(_ScanPanel):
    EXPORT_NAME = "hosts.csv"

    def __init__(self, parent, send_to_ports_cb=None):
        super().__init__(parent)
        self.send_to_ports_cb = send_to_ports_cb
        vbox = wx.BoxSizer(wx.VERTICAL)

        bar = self._toolbar(vbox)
        self.target_text = wx.TextCtrl(self, style=wx.TE_PROCESS_ENTER)
        self.target_text.SetFont(self._font())
        self.target_text.SetHint("网段或 IP，如 192.168.1.0/24、192.168.1.1-20")
        self.target_text.Bind(wx.EVT_TEXT_ENTER, self._on_start)
        bar.Add(self.target_text, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)

        detect_btn = wx.Button(self, label="探测", size=(64, -1))
        detect_btn.SetToolTip("探测本机网段")
        bar.Add(detect_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.start_btn = self._icon_btn('run.png', "开始", "开始扫描")
        self.stop_btn = self._icon_btn('stop.png', "停止", "停止扫描")
        self.stop_btn.Enable(False)
        bar.Add(self.start_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        bar.Add(self.stop_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        more_btn = self._more_btn()
        bar.Add(more_btn, 0, wx.ALIGN_CENTER_VERTICAL)

        win, adv = self._section(vbox, "高级")
        adv.Add(self._label(win, "超时(秒)"), 0, wx.ALIGN_CENTER_VERTICAL | wx.ALL, 4)
        self.timeout_spin = wx.SpinCtrlDouble(win, min=0.2, max=10.0, inc=0.2, initial=_PING_TIMEOUT)
        self.timeout_spin.SetDigits(1)
        adv.Add(self.timeout_spin, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
        adv.Add(self._label(win, "并发"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.workers_spin = wx.SpinCtrl(win, min=1, max=_PING_WORKERS_MAX, initial=_PING_WORKERS)
        adv.Add(self.workers_spin, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
        self.resolve_check = wx.CheckBox(win, label="解析主机名")
        self.resolve_check.SetValue(True)
        self.resolve_check.SetToolTip("反查 DNS、mDNS 与 NetBIOS 名称")
        adv.Add(self.resolve_check, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
        self.arp_check = wx.CheckBox(win, label="ARP 增强")
        self.arp_check.SetValue(True)
        adv.Add(self.arp_check, 0, wx.ALIGN_CENTER_VERTICAL)

        self._status_row(vbox)
        self._build_list(vbox)
        for col, (name, width) in enumerate((
                ("IP", 165), ("状态", 105), ("延迟(ms)", 95),
                ("MAC", 185), ("主机名", 195))):
            self._list_ctrl.InsertColumn(col, name, width=width)

        self._log_pane(vbox)
        self.SetSizer(vbox)

        menu = wx.Menu()
        self._menu_item(menu, "发送到端口扫描", self._on_send)
        menu.AppendSeparator()
        self._menu_item(menu, "导出 CSV", self._on_export)
        self._menu_item(menu, "清空结果", self._on_clear)
        menu.AppendSeparator()
        self._menu_item(menu, "以管理员身份重启", self._on_elevate)
        more_btn.Bind(wx.EVT_BUTTON, lambda event: self.PopupMenu(menu))

        detect_btn.Bind(wx.EVT_BUTTON, self._on_detect)
        self.start_btn.Bind(wx.EVT_BUTTON, self._on_start)
        self.stop_btn.Bind(wx.EVT_BUTTON, self._on_stop)
        self._list_ctrl.Bind(wx.EVT_LIST_ITEM_RIGHT_CLICK, self._on_copy)
        self._update_arp_hint()
        self._fill_default_network()

    def _fill_default_network(self):
        if self.target_text.GetValue().strip():
            return
        net = default_network()
        if net:
            self.target_text.SetValue(net['network'])
            self.status.SetLabel(f"默认网段 {net['network']}  ({net['iface']})")
        else:
            self.status.SetLabel("未探测到可用网段，可手动填写")

    def _default_network_text(self):
        net = default_network()
        return net['network'] if net else ''

    def _stop_summary(self):
        self.status.SetLabel(f"已停止 · {self.done}/{self.total}")

    def auto_start(self):
        if self.running:
            return
        self.stopping.clear()
        if self._stop_watch is not None:
            self._stop_watch.Stop()
        self._reset_progress(0)
        self._progress_update(0, 0, 0)
        self._set_running(True)
        try:
            self._run(interactive=False)
        except Exception as e:
            logging.error(f"自动扫描启动失败: {e}")
            self.log(f"自动扫描启动失败: {e}")
            self._set_running(False)

    def _update_arp_hint(self):
        if not scapy_available():
            self.arp_check.SetToolTip(f"未安装 scapy，仅用 ping 与 ARP 表（{scapy_install_hint()}）")
        elif not is_admin():
            self.arp_check.SetToolTip("未提权，ARP 增强需以管理员身份重启")
        else:
            self.arp_check.SetToolTip("使用 ARP 广播发现局域网设备")

    def _on_detect(self, event):
        nets = local_networks()
        if not nets:
            self.status.SetLabel("未探测到可用网段")
            return
        real = [n for n in nets if not n['virtual']] or nets
        if len(real) == 1:
            self._fill_target(real[0])
            return
        menu = wx.Menu()
        for net in real[:8]:
            label = f"{net['network']}  ({net['iface']})"
            if net['virtual']:
                label += "  [虚拟]"
            item = menu.Append(wx.ID_ANY, label)
            self.Bind(wx.EVT_MENU, lambda e, n=net: self._fill_target(n), item)
        self.PopupMenu(menu)

    def _fill_target(self, net):
        self.target_text.SetValue(net['network'])
        self.status.SetLabel(f"已填入 {net['network']}")

    def fill_targets(self, ips):
        current = self.target_text.GetValue().strip()
        existing = [t for t in re.split(r'[\s,;]+', current) if t]
        expanded = set()
        for token in existing:
            try:
                expanded.update(_addr_to_hosts(token))
            except ValueError:
                pass
        merged = [ip for ip in ips if ip not in expanded]
        if not merged:
            self.status.SetLabel("目标已包含全部主机")
            return
        self.target_text.SetValue('\n'.join(existing + merged))
        self.status.SetLabel(f"已回填 {len(merged)} 个主机")

    def _on_elevate(self, event):
        try:
            import Window as _Window
            _Window.restart_as_elevated()
        except Exception as e:
            logging.error(f"提权重启失败: {e}")
            self.log(f"提权重启失败: {e}")

    def _on_send(self, event):
        ips = self._selection_ips() or self._all_ips()
        if not ips:
            self.log("列表中没有可发送的主机")
            return
        if self.send_to_ports_cb:
            self.send_to_ports_cb(self._unique_ips(ips))

    def _run(self, interactive=True):
        target_text = self.target_text.GetValue().strip()
        if not target_text and not interactive:
            target_text = self._default_network_text()
            if target_text:
                self.target_text.SetValue(target_text)
        if not target_text:
            self.status.SetLabel("请先填写网段")
            self._set_running(False)
            return
        try:
            hosts = parse_targets(target_text)
        except ValueError as e:
            if interactive:
                wx.MessageBox(str(e), "提示", wx.OK | wx.ICON_INFORMATION, self)
            else:
                self.log(f"自动扫描跳过：网段无效（{e}）")
            self._set_running(False)
            return
        if interactive:
            if len(hosts) > 256 and not confirm_scope(self):
                self.status.SetLabel("已取消")
                self._set_running(False)
                return
        else:
            if len(hosts) > _MAX_AUTO_HOSTS:
                self.log(f"自动扫描跳过：网段包含 {len(hosts)} 个地址，超过上限 {_MAX_AUTO_HOSTS}")
                self.status.SetLabel("自动扫描已跳过")
                self._set_running(False)
                return
            self.log(f"自动扫描 {len(hosts)} 个主机：{target_text}")
        opts = {
            'hosts': hosts,
            'timeout': self.timeout_spin.GetValue(),
            'workers': self.workers_spin.GetValue(),
            'resolve': self.resolve_check.GetValue(),
            'use_arp': self.arp_check.GetValue(),
        }
        self.log(f"开始扫描 {len(hosts)} 个目标，并发 {min(opts['workers'], _PING_WORKERS_MAX)}，"
                 f"超时 {opts['timeout']:.1f} 秒")
        self._reset_progress(len(hosts))
        self._progress_update(0, len(hosts), 0)
        self._start_flusher(_FLUSH_INTERVAL)
        threading.Thread(target=self._run_task, args=(opts,), daemon=True).start()

    def _run_task(self, opts):
        hosts = opts['hosts']
        timeout = opts['timeout']
        workers = max(1, min(opts['workers'], _PING_WORKERS_MAX))
        resolve = opts['resolve']
        use_arp = opts['use_arp']

        host_set = set(hosts)
        rows = {}

        name_pool = ThreadPoolExecutor(max_workers=16) if resolve else None
        name_futures = {}
        name_found = {'n': 0}

        def schedule_name(ip):
            if name_pool is None or ip in name_futures:
                return
            if rows.get(ip, {}).get('host'):
                return
            name_futures[ip] = name_pool.submit(reverse_lookup, ip)

        def harvest_names():
            batch = []
            for ip, fut in list(name_futures.items()):
                if not fut.done():
                    continue
                del name_futures[ip]
                try:
                    name = fut.result()
                except Exception:
                    name = ''
                row = rows.get(ip)
                if row is None:
                    continue
                if name:
                    row['host'] = name
                    name_found['n'] += 1
                batch.append(self._host_row(row))
            if batch:
                self._queue_now(batch)

        def merge(ip, mac='', delay=None, method='ARP'):
            hit = rows.get(ip)
            if hit is None:
                hit = rows[ip] = {'ip': ip, 'delay': None, 'mac': '',
                                  'methods': set(), 'method': method}
            if mac and not hit['mac']:
                hit['mac'] = mac
            if delay is not None:
                hit['delay'] = delay
            hit['methods'].add(method)
            if 'Ping' in hit['methods']:
                hit['method'] = 'Ping'
            elif 'ARP' in hit['methods']:
                hit['method'] = 'ARP'
            else:
                hit['method'] = 'ARP表'
            schedule_name(ip)
            return hit

        use_scapy = use_arp and scapy_available() and is_admin()
        arp_timeout = max(0.8, min(timeout, 3.0))
        if use_arp and not use_scapy:
            if not scapy_available():
                self.log(f"未安装 scapy，跳过 ARP 增强扫描（{scapy_install_hint()}）")
            else:
                self.log("未提权，跳过 ARP 增强扫描")

        arp_count = {'n': 0}
        if use_scapy:
            self.log(f"正在执行 ARP 广播扫描，网段 {len(hosts)} 个地址")

            def arp_progress(done_count, result):
                batch = [self._host_row(merge(ip, mac=mac, method='ARP'))
                         for ip, mac in result.items() if ip not in arp_shown]
                arp_shown.update(result)
                if batch:
                    self._queue_now(batch)
                self._sync(found=len(rows))

            arp_shown = set()

            try:
                found = arp_sweep(hosts, timeout=arp_timeout, stop_event=self.stopping,
                                  progress=arp_progress)
                for ip, mac in found.items():
                    merge(ip, mac=mac, method='ARP')
                arp_count['n'] = len(found)
                self.log(f"ARP 扫描发现 {arp_count['n']} 台设备")
                if not found:
                    self.log("ARP 广播无响应，改用 TCP 触发并读取 ARP 表")
                    tcp_trigger(hosts, stop_event=self.stopping)
                    fallback = {ip: mac for ip, mac in read_arp_table().items() if ip in host_set}
                    if fallback:
                        self._queue_now([self._host_row(merge(ip, mac=mac, method='ARP表'))
                                         for ip, mac in fallback.items()])
                        self.log(f"ARP 表补充 {len(fallback)} 台设备")
            except Exception as e:
                self.log(f"ARP 扫描失败: {e}")

        pre_table = read_arp_table()
        pre_new = []
        for ip in hosts:
            if ip in pre_table and ip not in rows:
                pre_new.append(merge(ip, mac=pre_table[ip], method='ARP表'))
        if pre_new:
            self._queue_now(self._host_rows(pre_new))
            self.log(f"ARP 表补充 {len(pre_new)} 台设备")
        self._sync(found=len(rows))

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(ping_host, ip, timeout): ip for ip in hosts}
            try:
                for index, fut in enumerate(as_completed(futures), start=1):
                    if self.stopping.is_set():
                        for f in futures:
                            f.cancel()
                        break
                    ip = futures[fut]
                    try:
                        ok, delay = fut.result()
                    except Exception:
                        ok, delay = False, None
                    batch = []
                    if ok:
                        batch.append(self._host_row(merge(ip, delay=delay, method='Ping')))
                    self._sync(done=index, found=len(rows))
                    self._queue_now(batch)
                    harvest_names()
            finally:
                pool.shutdown(wait=False, cancel_futures=True)

        try:
            post_table = read_arp_table()
        except Exception as e:
            logging.warning(f"读取 ARP 表失败: {e}")
            post_table = {}
        post_new = 0
        for ip in hosts:
            if ip in post_table:
                before = ip in rows
                merge(ip, mac=post_table[ip], method='ARP表')
                if not before:
                    post_new += 1
        if post_new:
            self.log(f"ARP 表补充 {post_new} 台设备")

        if name_futures:
            wait(list(name_futures.values()), timeout=4)
            harvest_names()
        if name_pool is not None:
            name_pool.shutdown(wait=False, cancel_futures=True)

        ordered = [rows[ip] for ip in sorted(rows, key=_sort_ip)]
        if resolve and ordered:
            named = sum(1 for row in ordered if row.get('host'))
            self.log(f"解析到 {named}/{len(ordered)} 个主机名")
        self.found = len(ordered)
        if not self.stopping.is_set():
            self.done = self.total
        self._queue_now(self._host_rows(ordered))
        head = "已中止" if self.stopping.is_set() else "完成"
        detail = (f"在线 {len(ordered)} 台（Ping {self._count_method(ordered, 'Ping')}、"
                  f"ARP {self._count_method(ordered, 'ARP')}、"
                  f"ARP表 {self._count_method(ordered, 'ARP表')}）")
        self._finish(f"{head} · {len(ordered)} 台", detail)

    def _count_method(self, rows, method):
        return sum(1 for r in rows if r['method'] == method)

    def _host_row(self, row):
        delay = f"{row['delay']:.1f}" if row.get('delay') is not None else '-'
        state = "在线" if row.get('delay') is not None else "疑似在线"
        return (row['ip'], state, delay, _blank(row.get('mac')),
                _blank(row.get('host')))

    def _host_rows(self, rows):
        return [self._host_row(row) for row in rows]


# ==================== 端口扫描 ====================

class PortScanPanel(_ScanPanel):
    KEY_FIELDS = 2
    EXPORT_NAME = "ports.csv"
    PRESETS = (
        ("预设", ""),
        ("常用 100", "100"),
        ("常用 1000", "1000"),
        ("1-1024", "1-1024"),
        ("1-65535", "1-65535"),
        ("Web", "80,443,8080,8443,8000,8888,3000,5000,9000"),
    )

    def __init__(self, parent, send_to_hosts_cb=None):
        super().__init__(parent)
        self.send_to_hosts_cb = send_to_hosts_cb
        vbox = wx.BoxSizer(wx.VERTICAL)

        bar = self._toolbar(vbox)
        self.target_text = wx.TextCtrl(self, style=wx.TE_PROCESS_ENTER)
        self.target_text.SetFont(self._font())
        self.target_text.SetHint("目标，如 192.168.1.1 或 192.168.1.1-20")
        self.target_text.Bind(wx.EVT_TEXT_ENTER, self._on_start)
        bar.Add(self.target_text, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)

        self.port_text = wx.TextCtrl(self, size=(110, -1), style=wx.TE_PROCESS_ENTER)
        self.port_text.SetFont(self._font())
        self.port_text.SetHint("端口")
        self.port_text.Bind(wx.EVT_TEXT_ENTER, self._on_start)
        bar.Add(self.port_text, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)

        self.preset_choice = wx.Choice(self, choices=[p[0] for p in self.PRESETS], size=(96, -1))
        self.preset_choice.SetSelection(0)
        bar.Add(self.preset_choice, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)

        self.start_btn = self._icon_btn('run.png', "开始", "开始扫描")
        self.stop_btn = self._icon_btn('stop.png', "停止", "停止扫描")
        self.stop_btn.Enable(False)
        bar.Add(self.start_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        bar.Add(self.stop_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        more_btn = self._more_btn()
        bar.Add(more_btn, 0, wx.ALIGN_CENTER_VERTICAL)

        win, adv = self._section(vbox, "高级")
        adv.Add(self._label(win, "超时(秒)"), 0, wx.ALIGN_CENTER_VERTICAL | wx.ALL, 4)
        self.timeout_spin = wx.SpinCtrlDouble(win, min=0.1, max=10.0, inc=0.1, initial=_PORT_SCAN_TIMEOUT)
        self.timeout_spin.SetDigits(1)
        adv.Add(self.timeout_spin, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
        adv.Add(self._label(win, "并发"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self.workers_spin = wx.SpinCtrl(win, min=1, max=_CONNECT_WORKERS_MAX, initial=_CONNECT_WORKERS)
        adv.Add(self.workers_spin, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
        self.banner_check = wx.CheckBox(win, label="抓取 Banner")
        adv.Add(self.banner_check, 0, wx.ALIGN_CENTER_VERTICAL)

        self._status_row(vbox)
        self._build_list(vbox)
        for col, (name, width) in enumerate((
                ("IP", 175), ("端口", 85), ("服务", 115),
                ("耗时(ms)", 100), ("Banner", 240))):
            self._list_ctrl.InsertColumn(col, name, width=width)

        self._log_pane(vbox)
        self.SetSizer(vbox)

        menu = wx.Menu()
        self._menu_item(menu, "回填到主机发现", self._on_back)
        menu.AppendSeparator()
        self._menu_item(menu, "导出 CSV", self._on_export)
        self._menu_item(menu, "清空结果", self._on_clear)
        more_btn.Bind(wx.EVT_BUTTON, lambda event: self.PopupMenu(menu))

        self.start_btn.Bind(wx.EVT_BUTTON, self._on_start)
        self.stop_btn.Bind(wx.EVT_BUTTON, self._on_stop)
        self.preset_choice.Bind(wx.EVT_CHOICE, self._on_preset)
        self._list_ctrl.Bind(wx.EVT_LIST_ITEM_RIGHT_CLICK, self._on_copy)

    def _on_preset(self, event):
        index = self.preset_choice.GetSelection()
        if index <= 0:
            return
        token = self.PRESETS[index][1]
        if token == "100":
            value = ','.join(str(p) for p in _top_ports(100))
        elif token == "1000":
            value = ','.join(str(p) for p in _top_ports(1000))
        else:
            value = token
        self.port_text.SetValue(value)
        self.preset_choice.SetSelection(0)

    def set_targets(self, ips):
        current = self.target_text.GetValue().strip()
        existing = [t for t in re.split(r'[\s,;]+', current) if t]
        merged = [ip for ip in ips if ip not in existing]
        if not merged:
            self.status.SetLabel("目标已包含全部主机")
            return
        self.target_text.SetValue(', '.join(existing + merged))
        self.status.SetLabel(f"已接收 {len(merged)} 个主机")

    def _on_back(self, event):
        ips = self._unique_ips(self._selection_ips() or self._all_ips())
        if not ips:
            self.status.SetLabel("没有可回填的主机")
            return
        if self.send_to_hosts_cb:
            self.send_to_hosts_cb(ips)

    def _run(self):
        opts = {
            'target_text': self.target_text.GetValue(),
            'port_text': self.port_text.GetValue(),
            'timeout': self.timeout_spin.GetValue(),
            'workers': self.workers_spin.GetValue(),
            'banner': self.banner_check.GetValue(),
        }
        try:
            hosts, ports = parse_targets_and_ports(opts['target_text'], opts['port_text'])
        except ValueError as e:
            wx.MessageBox(str(e), "提示", wx.OK | wx.ICON_INFORMATION, self)
            self._set_running(False)
            return
        timeout = opts['timeout']
        workers = max(1, min(opts['workers'], _CONNECT_WORKERS_MAX))
        banner = opts['banner']
        total_conns = len(hosts) * len(ports)
        if total_conns > _MAX_CONNECTS and not confirm_scope(self):
            self.status.SetLabel("已取消")
            self._set_running(False)
            return
        self.log(f"开始扫描 {len(hosts)} 个主机、{len(ports)} 个端口，并发 {workers}，超时 {timeout:.1f} 秒")
        self._reset_progress(total_conns)
        self._progress_update(0, total_conns, 0)
        self._start_flusher(_FLUSH_INTERVAL)
        stop = self.stopping
        total = total_conns
        open_ports = {}
        lock = threading.Lock()
        state = {'done': 0, 'found': 0}
        tasks = [(ip, port) for ip in hosts for port in ports]

        def scan_one(task):
            ip, port = task
            if stop.is_set():
                return
            result = tcp_probe(ip, port, timeout, banner)
            batch = []
            with lock:
                state['done'] += 1
                if result is not None:
                    elapsed, text = result
                    open_ports.setdefault(ip, []).append(port)
                    state['found'] += 1
                    batch.append((ip, port, service_name(port),
                                  f"{elapsed:.1f}", _blank(text)))
                done_now = state['done']
                found_now = state['found']
            self._sync(done=done_now, found=found_now, rows=batch)

        def run_pool():
            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(scan_one, tasks))
            with lock:
                done = state['done']
                summary = {ip: sorted(ports) for ip, ports in open_ports.items()}
                found = state.get('found', 0)
            wx.CallAfter(self._port_done, done, total, summary, found, stop.is_set())

        threading.Thread(target=run_pool, daemon=True).start()

    def _port_done(self, done, total, open_ports, found, stopped):
        self._stop_flusher()
        self.done = done
        self.found = found
        self.progress.SetRatio(done / total if total else 0)
        self._flush_rows()
        self._set_running(False)
        elapsed = time.time() - self.start_ts
        suffix = "已中止" if stopped else "完成"
        self.status.SetLabel(f"{suffix} · {found} 个端口 · {len(open_ports)} 台主机 · {elapsed:.1f} 秒")
        for ip in sorted(open_ports, key=_sort_ip):
            ports = open_ports[ip]
            self.log(f"{ip} 开放 {len(ports)} 个端口: {','.join(str(p) for p in ports)}")


_TOP_CACHE = {}


def _top_ports(count):
    if count in _TOP_CACHE:
        return _TOP_CACHE[count]
    well_known = list(range(1, 1025))
    seen = set()
    result = []
    for port in well_known:
        if service_name(port):
            seen.add(port)
            result.append(port)
            if len(result) >= count:
                break
    for port in range(1025, 65536):
        if len(result) >= count:
            break
        if port in seen:
            continue
        if service_name(port):
            result.append(port)
    if len(result) < count:
        for port in _TCP_PORTS:
            if len(result) >= count:
                break
            if port not in result:
                result.append(port)
    result = sorted(result[:count])
    _TOP_CACHE[count] = result
    return result


# ==================== WiFi 详情面板 ====================

class WifiDetailPanel(wx.Panel):
    FIELDS = (
        ('BSSID', 'bssid'),
        ('信号', 'signal'),
        ('信道', 'channel'),
        ('频率', 'freq'),
        ('频段', 'band'),
        ('带宽', 'width'),
        ('加密', 'security'),
        ('连接', 'in_use'),
    )

    def __init__(self, parent):
        super().__init__(parent)
        self.SetBackgroundColour(wx.Colour(255, 255, 255))
        self.SetMinSize((250, -1))
        vbox = wx.BoxSizer(wx.VERTICAL)

        title = wx.StaticText(self, label="网络详情")
        title.SetFont(self._font(10, True))
        vbox.Add(title, 0, wx.LEFT | wx.TOP, 10)

        header = wx.BoxSizer(wx.HORIZONTAL)
        self.swatch = wx.StaticBitmap(self, bitmap=_wifi_swatch((180, 185, 192)))
        header.Add(self.swatch, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        self.ssid = wx.StaticText(self, label="未选择网络")
        self.ssid.SetFont(self._font(10, True))
        header.Add(self.ssid, 1, wx.ALIGN_CENTER_VERTICAL)
        vbox.Add(header, 0, wx.EXPAND | wx.ALL, 10)

        self.grid = wx.FlexGridSizer(cols=2, vgap=6, hgap=8)
        self.values = {}
        for label_text, field in self.FIELDS:
            label = wx.StaticText(self, label=label_text)
            label.SetFont(self._font(9))
            label.SetForegroundColour(wx.Colour(120, 126, 136))
            value = wx.StaticText(self, label="—")
            value.SetFont(self._font(9))
            self.values[field] = value
            self.grid.Add(label, 0, wx.ALIGN_TOP)
            self.grid.Add(value, 1, wx.EXPAND)
        self.grid.AddGrowableCol(1, 1)
        vbox.Add(self.grid, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        vbox.AddStretchSpacer(1)
        self.SetSizer(vbox)
        self.SetNetwork(None)

    def _font(self, size, bold=False):
        font = wx.Font(self.GetFont())
        font.SetPointSize(size)
        font.SetWeight(wx.FONTWEIGHT_BOLD if bold else wx.FONTWEIGHT_NORMAL)
        return font

    def SetNetwork(self, net):
        if net is None:
            self.swatch.SetBitmap(_wifi_swatch((180, 185, 192)))
            self.ssid.SetLabel("未选择网络")
            self.ssid.Wrap(205)
            for value in self.values.values():
                value.SetLabel("—")
            self.Layout()
            return
        colour = net.get('color') or (113, 128, 150)
        self.swatch.SetBitmap(_wifi_swatch(colour))
        self.ssid.SetLabel(str(net.get('ssid') or '(隐藏)'))
        self.ssid.Wrap(205)
        signal = net.get('signal')
        percent = net.get('percent')
        self.values['bssid'].SetLabel(net.get('bssid') or '—')
        self.values['signal'].SetLabel(f"{signal} dBm ({percent}%)")
        self.values['channel'].SetLabel(str(net.get('channel') or '—'))
        self.values['freq'].SetLabel(f"{net.get('freq')} MHz" if net.get('freq') else '—')
        self.values['band'].SetLabel(net.get('band') or '—')
        self.values['width'].SetLabel(f"{net.get('width')} MHz" if net.get('width') else '—')
        self.values['security'].SetLabel(net.get('security') or '开放')
        self.values['security'].Wrap(170)
        self.values['in_use'].SetLabel('是' if net.get('in_use') else '否')
        self.Layout()


# ==================== WiFi 扫描面板 ====================

class WifiScanPanel(_ScanPanel):
    KEY_FIELDS = 2
    EXPORT_NAME = "wifi.csv"

    def __init__(self, parent):
        super().__init__(parent)
        vbox = wx.BoxSizer(wx.VERTICAL)

        bar = self._toolbar(vbox)
        self.start_btn = self._icon_btn('run.png', "扫描", "扫描周围 WiFi 网络")
        self.stop_btn = self._icon_btn('stop.png', "停止", "停止扫描")
        self.stop_btn.Enable(False)
        bar.Add(self.start_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        bar.Add(self.stop_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        hint = self._label(self, "扫描WiFi")
        bar.Add(hint, 1, wx.ALIGN_CENTER_VERTICAL)
        more_btn = self._more_btn()
        bar.Add(more_btn, 0, wx.ALIGN_CENTER_VERTICAL)

        self._status_row(vbox)

        list_box = wx.BoxSizer(wx.VERTICAL)
        self._build_list(list_box, wx.LC_SINGLE_SEL)
        vbox.Add(list_box, 3, wx.EXPAND)
        for col, (name, width) in enumerate((
                ("SSID", 195), ("BSSID", 160), ("信号(dBm)", 85),
                ("强度", 65), ("信道", 65), ("频段", 80),
                ("带宽", 80), ("加密", 150), ("连接", 55))):
            self._list_ctrl.InsertColumn(col, name, width=width)
        self._row_colors = {}
        self._networks_by_key = {}
        self._color_images = wx.ImageList(14, 14, True)
        self._color_lookup = {}
        for index, colour in enumerate(_WIFI_COLORS):
            self._color_images.Add(_wifi_swatch(colour))
            self._color_lookup[colour] = index
        self._list_ctrl.SetImageList(self._color_images, wx.IMAGE_LIST_SMALL)

        bottom = wx.BoxSizer(wx.HORIZONTAL)
        self.chart = WifiChart(self)
        bottom.Add(self.chart, 1, wx.EXPAND | wx.ALL, 10)
        bottom.Add(wx.StaticLine(self, style=wx.LI_VERTICAL), 0,
                   wx.EXPAND | wx.TOP | wx.BOTTOM, 12)
        self.detail = WifiDetailPanel(self)
        bottom.Add(self.detail, 0, wx.EXPAND | wx.TOP | wx.BOTTOM | wx.RIGHT, 10)
        vbox.Add(bottom, 2, wx.EXPAND)

        self._log_pane(vbox)
        self.SetSizer(vbox)

        menu = wx.Menu()
        self._menu_item(menu, "导出 CSV", self._on_export)
        self._menu_item(menu, "清空结果", self._on_clear)
        if sys_type != 'Windows':
            menu.AppendSeparator()
            self._menu_item(menu, "以管理员身份重启", self._on_elevate)
        more_btn.Bind(wx.EVT_BUTTON, lambda event: self.PopupMenu(menu))

        self.start_btn.Bind(wx.EVT_BUTTON, self._on_start)
        self.stop_btn.Bind(wx.EVT_BUTTON, self._on_stop)
        self._list_ctrl.Bind(wx.EVT_LIST_ITEM_RIGHT_CLICK, self._on_copy)
        self._list_ctrl.Bind(wx.EVT_LIST_ITEM_SELECTED, self._on_selection)
        self._list_ctrl.Bind(wx.EVT_LIST_ITEM_DESELECTED, self._on_selection)

    def _on_elevate(self, event):
        try:
            import Window as _Window
            _Window.restart_as_elevated()
        except Exception as e:
            logging.error(f"提权重启失败: {e}")
            self.log(f"提权重启失败: {e}")

    def _stop_summary(self):
        self.status.SetLabel(f"已停止 · {self.done}/{self.total}")

    def auto_start(self):
        if self.running:
            return
        self.stopping.clear()
        self._reset_progress(0)
        self._progress_update(0, 0, 0)
        self._set_running(True)
        try:
            self._run()
        except Exception as e:
            logging.error(f"自动扫描失败: {e}")
            self.log(f"自动扫描失败: {e}")
            self._set_running(False)

    def _on_clear(self, event):
        super()._on_clear(event)
        self.chart.SetNetworks([])
        self.detail.SetNetwork(None)

    def _list_clear(self):
        self._row_colors = {}
        self._networks_by_key = {}
        super()._list_clear()

    def _on_selection(self, event):
        wx.CallAfter(self._sync_selection)
        event.Skip()

    def _sync_selection(self):
        row = self._list_ctrl.GetFirstSelected()
        net = None
        if row >= 0:
            key = ':'.join((self._list_ctrl.GetItemText(row, 0),
                            self._list_ctrl.GetItemText(row, 1)))
            net = self._networks_by_key.get(key)
        self.chart.SetSelected(net)
        self.detail.SetNetwork(net)

    def _flush_rows(self):
        super()._flush_rows()
        if not self._row_colors or not self._list_ctrl:
            return
        self._list_ctrl.Freeze()
        try:
            for key, colour in self._row_colors.items():
                index = self._row_index.get(key)
                image = self._color_lookup.get(colour)
                if index is not None and image is not None:
                    self._list_ctrl.SetItemImage(index, image)
        finally:
            self._list_ctrl.Thaw()

    def _row_key(self, net):
        return ':'.join((str(net.get('ssid') or '(隐藏)'),
                         str(net.get('bssid') or '')))

    def _wifi_row(self, net):
        return (
            net.get('ssid') or '(隐藏)',
            net.get('bssid') or '',
            str(net.get('signal', '')),
            f"{net.get('percent', 0)}%",
            str(net.get('channel') or ''),
            net.get('band') or '',
            f"{net.get('width') or 20} MHz",
            net.get('security') or '开放',
            '是' if net.get('in_use') else '',
        )

    def _run(self):
        self._list_clear()
        self.chart.SetNetworks([])
        self.detail.SetNetwork(None)
        self.progress.SetRatio(0)
        self.status.SetLabel("正在扫描 WiFi...")
        self.log("开始扫描 WiFi 网络")
        threading.Thread(target=self._scan_thread, daemon=True).start()

    def _scan_thread(self):
        started = time.time()
        try:
            networks, notes = wifi_scan()
            error = ''
        except Exception as e:
            networks, notes, error = [], [], str(e)
        wx.CallAfter(self._scan_done, networks, notes, error, time.time() - started)

    def _scan_done(self, networks, notes, error, elapsed):
        if self._stop_watch is not None:
            self._stop_watch.Stop()
            self._stop_watch = None
        stopped = self.stopping.is_set()
        self.done = self.total = len(networks)
        self.found = len(networks)
        self.progress.SetRatio(1 if networks else 0)
        self.chart.SetSelected(None)
        self.detail.SetNetwork(None)
        self._networks_by_key = {}
        if error:
            self.log(f"扫描失败: {error}")
            self.status.SetLabel("扫描失败")
        elif not networks:
            self.status.SetLabel(f"未发现网络 · {elapsed:.1f} 秒")
        else:
            self._networks_by_key = {self._row_key(net): net for net in networks}
            self._row_colors = {self._row_key(net): net.get('color') for net in networks}
            self._queue_rows([self._wifi_row(net) for net in networks])
            self._flush_rows()
            self.chart.SetNetworks(networks)
            suffix = "已停止" if stopped else "完成"
            self.status.SetLabel(f"{suffix} · {len(networks)} 个网络 · {elapsed:.1f} 秒")
        for text in notes:
            self.log(text)
        self._set_running(False)
        self._flush_rows()


# ==================== 页面注册 ====================

HOST_TITLE = "主机发现"
PORT_TITLE = "端口扫描"


class ScanPage(wx.Panel):
    def __init__(self, parent):
        super().__init__(parent)


def create_containers(book):
    return ScanPage(book), ScanPage(book), ScanPage(book)


def build_panels(host_container, port_container, wifi_container):
    host_panel = HostDiscoveryPanel(host_container)
    port_panel = PortScanPanel(port_container)
    wifi_panel = WifiScanPanel(wifi_container)
    for container, panel in ((host_container, host_panel), (port_container, port_panel),
                             (wifi_container, wifi_panel)):
        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(panel, 1, wx.EXPAND)
        container.SetSizer(sizer)
        container.Layout()

    state = {'book': None, 'anchor': None}

    def switch(title):
        book = state['book']
        anchor = state['anchor']
        if book is None:
            return
        try:
            target = -1
            for i in range(book.GetPageCount()):
                if book.GetPageText(i) == title:
                    target = i
                    break
            if target < 0:
                logging.warning(f"未找到扫描子页: {title}")
                return
            if anchor:
                for i in range(book.GetPageCount()):
                    if book.GetPageText(i) == anchor and book.GetSelection() != i:
                        book.SetSelection(i)
                        break
            book.SetSelection(target)
        except Exception as e:
            logging.warning(f"页面切换失败: {e}")

    def bind(book_ctrl, anchor_title):
        state['book'] = book_ctrl
        state['anchor'] = anchor_title

    def send_to_ports(ips):
        port_panel.set_targets(ips)
        switch(PORT_TITLE)

    def send_to_hosts(ips):
        host_panel.fill_targets(ips)
        switch(HOST_TITLE)

    host_panel.send_to_ports_cb = send_to_ports
    port_panel.send_to_hosts_cb = send_to_hosts
    host_panel.bind_book = bind

    def auto_scan():
        prefs = scan_preferences()
        if not prefs['auto_start']:
            return
        wx.CallLater(300, host_panel.auto_start)
        try:
            available = has_wifi_hardware()
        except Exception:
            available = False
        if prefs['wifi_auto'] and available:
            wx.CallLater(800, wifi_panel.auto_start)
        elif prefs['wifi_auto']:
            logging.info("未检测到无线网卡，跳过自动 WiFi 扫描")

    wx.CallLater(600, auto_scan)
    return host_panel, port_panel, wifi_panel
