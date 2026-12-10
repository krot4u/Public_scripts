#!/usr/bin/env python3
import argparse
import configparser
import fcntl
import hashlib
import grp
from getpass import getpass
import ipaddress
import json
from pathlib import Path
import re
import stat
import socket
import subprocess
import tempfile
import os
import sys
import time


VERSION = '2026.12.09.1'
STATE = 'data/qra-beta'
MCP_CONFIG = 'pistar-mcp/pistar-mcp.ini'
MCP_BINARY = 'usr/bin/pistar-mcp'
MCP_STOCK_SHA256 = 'b7ed0c94357c35bc95ce24fcdcac578340cc70900dfd76e67bc530018e630572'
MCP_PREVIOUS_BRANDED_SHA256 = 'f7ef81c61e78ba21e9a35c8b6478d3cb4b17b817fdee57bbab1f2aa137a47de9'
MCP_BRANDED_SHA256 = '3da9e1344b568e8c4a32edc92e0a45a21d1063811ccb90c59f70814d6e139166'
MCP_LOGO_START = 11129984
MCP_LOGO_SIZE = 7086
QRA_LOGO = 'qra-logo-nav.png'
QRA_XLX_HOST = 'qra-team.online'
QRA_DMR_IDS = 'https://qra-team.online/files/dmrid.dat'
QRA_P25_ADDRESS = '10.0.213.2'
QRA_YSF_ADDRESS = '10.0.213.74'
QRA_VPN_AUTH = 'https://qra-team.online/api/xlx-auth'
QRA_VPN_API = 'https://vpn.qra-team.online/api/v1'
RADIOS = {
    'mmdvmhost': 'mmdvmhost/MMDVM-Host.ini',
    'dmrgateway': 'dmrclients/DMRGateway.ini',
    'dmr2nxdn': 'dmrclients/DMR2NXDN.ini',
    'dmr2ysf': 'dmrclients/DMR2YSF.ini',
    'p25gateway': 'p25clients/P25Gateway.ini',
    'ysfgateway': 'ysfclients/YSFGateway.ini',
    'nxdngateway': 'nxdnclients/NXDNGateway.ini',
    'displaydriver': 'mmdvmhost/MMDVM-Display.ini',
    'dstarrepeater': 'dstarrepeater/dstarrepeater.ini',
    'dstargateway': 'dstarclients/DStarGateway.ini',
}
LISTS = {
    'dmr-ids': 'DMRIds.dat', 'nxdn-ids': 'NXDN.csv', 'xlx': 'XLXHosts.txt',
    'p25-local': 'P25Hosts.txt', 'nxdn-local': 'NXDNHosts.txt',
    'ysf-json': 'YSFHosts.json', 'fcs': 'FCSRooms.txt',
    'dcs': 'DCS_Hosts.txt', 'dextra': 'DExtra_Hosts.txt',
    'dmr-hosts': 'DMR_Hosts.txt', 'nextion-groups': 'groups.txt',
    'nextion-users': 'users.txt', 'dmr-callsigns': 'dmrid.dat',
}
TUNNEL_GATEWAYS = {'p25gateway', 'ysfgateway'}
BINDINGS = {
    'xlx': [('dmrgateway', 'XLX Network', 'File')],
    'ysf-json': [('ysfgateway', 'YSF Network', 'Hosts')],
    'fcs': [('ysfgateway', 'FCS Network', 'Rooms')],
    'dmr-ids': [('mmdvmhost', 'DMR Id Lookup', 'File')],
    'nxdn-ids': [('mmdvmhost', 'NXDN Id Lookup', 'File')],
    'nextion-groups': [('displaydriver', 'Nextion', 'GroupsFile')],
}
NATIVE_HOSTS = {
    'p25-local': 'p25clients/P25_Custom_Hosts.txt',
    'nxdn-local': 'nxdnclients/NXDN_Custom_Hosts.txt',
}
QRA_NATIVE_HOSTS = {
    'p25-local': f'496\t{QRA_P25_ADDRESS}\t41001\n'.encode(),
    'nxdn-local': b'9\tnxdn.qra-team.online\t41400\n',
}
QRA_YSF_HOSTS = 'ysfclients/YSFHosts.json'
SERVICE_FILES = {
    'qra-beta-firewall': {'firewall.json'},
    'qra-beta-wireguard': {'wgP25.conf'},
    'qra-beta-speedtest': {'speedtest.json', 'agent.py'},
    'qra-beta-radio': set(),
}
SERVICES = tuple(SERVICE_FILES)
TOOLS = ('install.sh', 'qra_beta.py', 'agent.py', *SERVICES)


def release(root):
    marker = root / 'etc/pistar-os-release'
    data = marker.read_text().splitlines() if marker.is_file() else []
    if not data or data[0] != 'Pi-Star OS' or f'Version: {VERSION}' not in data or 'Architecture: armhf' not in data:
        raise ValueError(f'Требуется Pi-Star OS {VERSION} (armhf)')
    return VERSION


def patch_ini(text, edits):
    section_line = re.compile(r'^\s*\[([^]]+)\]\s*(?:[#;].*)?$')
    key_line = re.compile(r'^\s*([^#;=]+?)\s*=')
    if not isinstance(edits, dict):
        raise ValueError('INI: ожидается объект с секциями')
    lines = text.splitlines(keepends=True)
    for section, pairs in edits.items():
        if not isinstance(pairs, dict) or not re.fullmatch(r'[A-Za-z0-9 ._-]+', section):
            raise ValueError('INI: неверная секция')
        headings = [(i, match[1]) for i, line in enumerate(lines)
                    if (match := section_line.fullmatch(line.rstrip('\r\n')))]
        matches = [i for i, name in headings if name == section]
        if len(matches) != 1:
            raise ValueError(f'INI: секция [{section}] должна встречаться ровно один раз')
        start = matches[0] + 1
        end = next((i for i, _ in headings if i >= start), len(lines))
        for key, value in pairs.items():
            if not isinstance(value, str) or any(c in value for c in '\r\n\0') or not re.fullmatch(r'[A-Za-z0-9_.-]+', key):
                raise ValueError(f'INI: неверное значение для [{section}] {key}')
            matches = [i for i in range(start, end) if (match := key_line.match(lines[i])) and match[1] == key]
            if len(matches) > 1:
                raise ValueError(f'INI: повторяется [{section}] {key}')
            index = matches[0] if matches else end
            if not matches and index and not lines[index - 1].endswith('\n'):
                lines[index - 1] += '\n'
            lines[index:index + bool(matches)] = [f'{key}={value}\n']
            end += not matches
    return ''.join(lines)


def read_input(source):
    if source.startswith('https://'):
        return subprocess.check_output(['curl', '-4', '-fsS', '--proto', '=https', '--max-time', '45',
                                        '--max-filesize', '40000000', '--', source])
    path = Path(source)
    if not path.is_absolute():
        raise ValueError('Для входного файла нужен абсолютный путь')
    return path.read_bytes()


def ysf_content(base, extra, upper):
    document = json.loads(base)
    if not isinstance(document, dict) or not isinstance(document.get('reflectors'), list):
        raise ValueError('YSF: требуется объект JSON с массивом reflectors')
    reflectors = {}
    for row in document['reflectors']:
        if row.get('ipv4'):
            reflectors[row['designator']] = dict(row, ipv6=None)
    for line in extra.splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        designator, name, description, address, port, count, *_ = line.split(';')
        if not re.fullmatch(r'\d{5}', designator) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]*', address) or not 1 <= int(port) <= 65535:
            raise ValueError('YSF: неверная запись локального списка')
        reflectors[designator] = dict(designator=designator, country='XX', name=name,
                                      description=description, use_xx_prefix=True,
                                      user_count=count, ipv4=address, ipv6=None, port=int(port))
    if not reflectors:
        raise ValueError('YSF: список IPv4 пуст')
    for row in reflectors.values():
        for field in ('country', 'name', 'description'):
            if upper and isinstance(row.get(field), str):
                row[field] = row[field].upper()
    document['reflectors'] = list(reflectors.values())
    return (json.dumps(document, ensure_ascii=False) + '\n').encode()


def list_content(kind, options):
    if not isinstance(options, dict) or set(options) - {'source', 'extra', 'extra_lines', 'upper'} or 'source' not in options:
        raise ValueError(f'{kind}: укажите source и при необходимости extra')
    base = read_input(options['source']).decode('utf-8-sig')
    extra = read_input(options['extra']).decode('utf-8-sig') if 'extra' in options else ''
    extra_lines = options.get('extra_lines', [])
    if not isinstance(extra_lines, list) or not all(isinstance(line, str) and len(line.splitlines()) == 1 for line in extra_lines):
        raise ValueError(f'{kind}: extra_lines должен содержать отдельные строки')
    if kind == 'dmr-ids' and options.get('extra') == QRA_DMR_IDS:
        extra = qra_dmr_id_rows(extra, extra_lines)
        extra_lines = []
    if extra_lines:
        extra += '\n' + '\n'.join(extra_lines)
    if kind == 'ysf-json':
        return ysf_content(base, extra, options.get('upper', False))
    if '<html' in (base + extra).lower() or '\0' in base + extra:
        raise ValueError(f'{kind}: ожидался текстовый справочник')
    if not any(row.strip() and not row.lstrip().startswith('#') for row in base.splitlines()):
        raise ValueError(f'{kind}: пустой справочник')
    if kind == 'xlx':
        entries = {}
        for row in (base + '\n' + extra).splitlines():
            value = row.strip()
            if not value or value.startswith('#'):
                entries[row] = row
                continue
            designator, address, module = value.split(';')
            if not re.fullmatch(r'[A-Za-z0-9]{3}', designator) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]*', address) or not module.isdecimal():
                raise ValueError('XLX: неверная запись справочника')
            entries[designator.upper()] = value
        return ('\n'.join(entries.values()) + '\n').encode()
    rows = (base.rstrip('\n') + ('\n' + extra if extra else '')).splitlines()
    if kind == 'fcs' and options.get('upper'):
        rows = [row.upper() for row in rows]
    return ('\n'.join(dict.fromkeys(rows)) + '\n').encode()


def qra_dmr_id_rows(text, local_rows):
    entries = {}
    for row in text.splitlines():
        if not row.strip():
            continue
        match = re.fullmatch(r'([1-9][0-9]{0,7});([A-Za-z0-9_/-]+);?', row.strip())
        if not match or int(match[1]) > 16777215:
            raise ValueError('Неверная запись в справочнике DMR ID QRA-Team')
        entries[match[1]] = f'{match[1]}\t{match[2]}'
    if not entries:
        raise ValueError('Справочник DMR ID QRA-Team пуст')
    unregistered = [row for row in local_rows if row.strip() and row.split(maxsplit=1)[0] not in entries]
    return '\n'.join([*entries.values(), *unregistered])


def validate_wireguard(path, qra_routes=False):
    return wireguard_config(Path(path).read_text(), qra_routes)


def wireguard_config(data, qra_routes=False):
    fields = {'PrivateKey', 'Address', 'ListenPort', 'PublicKey', 'PresharedKey',
              'Endpoint', 'AllowedIPs', 'PersistentKeepalive'}
    output = []
    if qra_routes and len(re.findall(r'^\s*\[Peer\]\s*$', data, re.MULTILINE)) != 1:
        raise ValueError('Укажите конфигурацию WireGuard с одним пиром QRA')
    if qra_routes and len(re.findall(r'^\s*AllowedIPs\s*=', data, re.MULTILINE)) != 1:
        raise ValueError('В конфигурации WireGuard требуется один список AllowedIPs')
    for raw in data.splitlines():
        line = raw.split('#', 1)[0].strip()
        if not line or line in ('[Interface]', '[Peer]'):
            output.append(raw)
            continue
        key, sep, value = line.partition('=')
        if not sep or key.strip() not in fields:
            raise ValueError('WireGuard: неподдерживаемое поле или shell hook')
        if key.strip() in ('Address', 'AllowedIPs'):
            networks = []
            for network in value.split(','):
                prefix = ipaddress.IPv4Interface(network.strip())
                if prefix.network.prefixlen == 0:
                    raise ValueError('WireGuard: маршрут по умолчанию запрещён для профиля QRA')
                networks.append(prefix)
            if qra_routes and key.strip() == 'AllowedIPs':
                missing = [f'{address}/32' for address in (QRA_P25_ADDRESS, QRA_YSF_ADDRESS)
                           if not any(ipaddress.IPv4Address(address) in ip.network for ip in networks)]
                raw = 'AllowedIPs = ' + ', '.join([*(str(ip) for ip in networks), *missing])
        if key.strip() == 'Endpoint':
            host, port = value.strip().rsplit(':', 1)
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]*', host) or not 1 <= int(port) <= 65535:
                raise ValueError('WireGuard: неверный endpoint')
            address = socket.getaddrinfo(host, int(port), socket.AF_INET, socket.SOCK_DGRAM)[0][4][0]
            raw = f'Endpoint = {address}:{port}'
        output.append(raw)
    return ('\n'.join(output) + '\n').encode()


def vpn_request(url, api_key=None, payload=None):
    options = ['header = "Accept: application/json"']
    if api_key:
        options.append('header = ' + json.dumps('X-API-Key: ' + api_key))
    if payload is not None:
        options.append('header = "Content-Type: application/json"')
        options.append('data-binary = ' + json.dumps(json.dumps(payload)))
    result = subprocess.run(
        ['curl', '-q', '-4', '-fsS', '--proto', '=https', '--max-time', '15', '--config', '-', url],
        input='\n'.join(options) + '\n', text=True, capture_output=True,
    )
    if result.returncode:
        raise ValueError(f'Сервис настройки QRA недоступен (curl {result.returncode}). Повторите запуск установщика.')
    return json.loads(result.stdout) if result.stdout.strip() else None


def qra_peer_config(callsign, password):
    login = vpn_request(QRA_VPN_AUTH, payload={'callsign': callsign, 'password': password})
    key = login.get('vpn_api_key') if isinstance(login, dict) else None
    if not isinstance(key, str) or not re.fullmatch(r'[!-~]+', key) or not login.get('authorized'):
        raise ValueError('QRA не принял пароль XLX или для станции не выдан доступ к YSF и P25')
    servers = vpn_request(f'{QRA_VPN_API}/server/all', api_key=key)
    for server in servers:
        for peer in server.get('peers', []):
            if peer.get('name', '').upper() == callsign:
                return peer['configuration']
    peer = vpn_request(f'{QRA_VPN_API}/peer/add', api_key=key, payload={'server_interface': 'wg0'})
    if not peer.get('id') or not peer.get('configuration'):
        raise ValueError('QRA не выдал конфигурацию станции')
    fields = ('address', 'v6_address', 'private_key', 'public_key', 'shared_key',
              'server_id', 'dns', 'allowed_ips', 'keep_alive', 'configuration')
    edit = {field: peer.get(field, '') for field in fields}
    edit.update(id=str(peer['id']), name=callsign)
    vpn_request(f'{QRA_VPN_API}/peer/edit', api_key=key, payload=edit)
    return peer['configuration']


def setup_wireguard(profile, path, installed=None):
    if not profile.get('complete_mcp_setup') or profile.get('rx_only'):
        return None
    gateway = profile['ini']['dmrgateway']
    callsign = gateway['Info']['Callsign']
    old_gateway = (installed or {}).get('ini', {}).get('dmrgateway', {})
    if path.is_file() and old_gateway.get('Info', {}).get('Callsign') == callsign:
        data = validate_wireguard(path, qra_routes=True)
    else:
        source = qra_peer_config(callsign, gateway['XLX Network']['Password'])
        rows = []
        for line in source.splitlines():
            field, _, value = line.partition('=')
            field = field.strip()
            if field == 'AllowedIPs':
                line = 'AllowedIPs = ' + ', '.join(f'{ip}/32' for ip in (QRA_P25_ADDRESS, QRA_YSF_ADDRESS))
            elif field == 'Address':
                line = 'Address = ' + ', '.join(ip.strip() for ip in value.split('#', 1)[0].split(',') if ':' not in ip)
            elif field == 'DNS':
                continue
            rows.append(line)
        data = wireguard_config('\n'.join(rows), qra_routes=True)
    profile['wireguard'] = str(path)
    return data


def dstar_content(lists):
    reflectors = {}
    for kind, reflector_type in (('dcs', 'DCS'), ('dextra', 'XRF')):
        for row in lists.get(kind, b'').decode().splitlines():
            value = row.split('#', 1)[0].split()
            if not value:
                continue
            name, address = value[:2]
            if not re.fullmatch(r'[A-Z0-9]{6}', name) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]*', address):
                raise ValueError(f'{kind}: неверная запись локального списка D-Star')
            reflectors[name] = dict(name=name, reflector_type=reflector_type, ipv4=address)
    return json.dumps(dict(reflectors=list(reflectors.values()))).encode()


def merge_native_hosts(contents, values):
    start, end = '# BEGIN QRA', '# END QRA'
    left, marker, right = contents.partition(start)
    if marker:
        _, separator, suffix = right.partition(end)
        if not separator:
            raise ValueError('Незакрытый блок записей QRA в списке шлюза')
        contents = left + suffix.removeprefix('\n')
    rows = [row for row in values.decode().splitlines() if row.strip() and not row.lstrip().startswith('#')]
    keys = {row.split()[0] for row in rows}
    foreign = [row for row in contents.splitlines() if not row.split() or row.split()[0] not in keys]
    return ('\n'.join([*foreign, start, *rows, end]) + '\n').encode()


def qra_gateway_hosts(root, profile, lists=None):
    lists = lists or {}
    changes = {}
    for kind, relative in NATIVE_HOSTS.items():
        if kind == 'p25-local' and profile.get('rx_only'):
            continue
        data = lists.get(kind, QRA_NATIVE_HOSTS[kind])
        target = root / 'data/etc' / relative
        live = root / 'etc' / relative
        if target.is_file() and live.is_file() and os.path.samefile(target, live):
            changes[target] = merge_native_hosts(target.read_text(), data), stat.S_IMODE(target.stat().st_mode)
    if not profile.get('rx_only'):
        target = root / 'data/etc' / QRA_YSF_HOSTS
        live = root / 'etc' / QRA_YSF_HOSTS
        bound = (target.is_file() and live.is_file() and os.path.samefile(target, live)) or (
            target.parent.is_dir() and live.parent.is_dir() and os.path.samefile(target.parent, live.parent))
        if bound:
            base = target.read_text() if target.is_file() else '{"reflectors":[]}'
            document = json.loads(base)
            entry = f'00499;XLX499;XLX-QRA;{QRA_YSF_ADDRESS};42000;006'
            qra = json.loads(ysf_content('{"reflectors":[]}', entry, False))['reflectors'][0]
            old = document['reflectors']
            if [r for r in old if r.get('designator') == '00499'] != [qra]:
                document['reflectors'] = [r for r in old if r.get('designator') != '00499'] + [qra]
                base = json.dumps(document, ensure_ascii=False) + '\n'
            changes[target] = base.encode(), 0o644
    return changes


def frequency_hz(text):
    value = text.strip().replace(',', '.')
    if not re.fullmatch(r'[0-9]{1,3}(?:\.[0-9]{1,6})?', value):
        raise ValueError('Укажите частоту в МГц, например 433.500')
    whole, _, frac = value.partition('.')
    hz = int(whole) * 1000000 + int(frac.ljust(6, '0'))
    if hz < 1000000:
        raise ValueError('Частота должна быть больше или равна 1 МГц')
    return str(hz)


def station_profile(callsign, dmr_id, rx_mhz, tx_mhz, port, password, gateway_sections):
    callsign = callsign.strip().upper()
    if not re.fullmatch(r'[A-Z0-9]{3,8}', callsign):
        raise ValueError('Позывной должен содержать от 3 до 8 букв и цифр')
    if not re.fullmatch(r'[1-9][0-9]{6}', dmr_id):
        raise ValueError('DMR ID должен содержать 7 цифр')
    if not re.fullmatch(r'/dev/(?:tty[A-Za-z0-9]+|serial[01])', port):
        raise ValueError('Укажите последовательный порт модема, например /dev/ttyAMA0')
    if not password or len(password) > 128 or any(c in password for c in '#"\r\n\0') or password.strip() != password:
        raise ValueError('Ошибка в формате пароля XLX')
    rx, tx = frequency_hz(rx_mhz), frequency_hz(tx_mhz)
    duplex = '0' if rx == tx else '1'
    gateway = {name: {'Enabled': '0'} for name in gateway_sections}
    gateway.update({
        'General': {'Id': dmr_id},
        'Info': {'Callsign': callsign, 'RXFrequency': rx, 'TXFrequency': tx, 'Duplex': duplex},
        'XLX Network': {'Enabled': '1', 'Id': dmr_id, 'Port': '62030', 'Startup': '499',
                        'Slot': '2', 'TG': '9', 'Base': '94000', 'Module': 'A', 'Password': password},
    })
    host = {section: {'Enable': '0'} for section in ('CW Id', 'D-Star', 'D-Star Network',
        'DMR Trunking', 'System Fusion', 'System Fusion Network', 'P25', 'P25 Network',
        'NXDN', 'NXDN Network', 'POCSAG', 'POCSAG Network', 'FM', 'FM Network')}
    host.update({
        'General': {'Callsign': callsign, 'Id': dmr_id, 'Duplex': duplex},
        'Modem': {'Protocol': 'uart', 'UARTPort': port, 'UARTSpeed': '115200',
                  'RXFrequency': rx, 'TXFrequency': tx, 'TXInvert': '0', 'TXDelay': '50'},
        'DMR': {'Enable': '1', 'SelfOnly': '1'},
        'DMR Network': {'Enable': '1', 'LocalAddress': '127.0.0.1', 'LocalPort': '62032',
                        'GatewayAddress': '127.0.0.1', 'GatewayPort': '62031', 'Slot1': duplex, 'Slot2': '1'},
    })
    return {
        'complete_mcp_setup': True,
        'radio_after_mcp': ['mmdvmhost', 'dmrgateway'],
        'speedtest': {'host': '83.147.247.112', 'port': 55219},
        'lists': {
            'xlx': {'source': '/etc/dmrclients/XLXHosts.txt', 'extra_lines': [f'499;{QRA_XLX_HOST};4001']},
            'dmr-ids': {'source': '/etc/mmdvmhost/DMRIds.dat', 'extra': QRA_DMR_IDS,
                        'extra_lines': [f'{dmr_id}\t{callsign}']},
        },
        'ini': {'mmdvmhost': host, 'dmrgateway': gateway,
                'ysfgateway': {'YSF Network': {'ReloadTime': '1'}}},
    }


def ask_station(root):
    if not sys.stdin.isatty():
        raise ValueError('Для настройки откройте интерактивный сеанс SSH')
    detected = load_profile(root / 'data/var/lib/pistar-mcp/hardware.json').get('ports', [])
    port_default = detected[0] if len(detected) == 1 else ''
    callsign = input('Позывной станции QRA: ')
    dmr_id = input('DMR ID: ').strip()
    rx = input('Частота RX в МГц (например 433.500): ').strip()
    tx = input('Частота TX в МГц (Enter = частота RX): ').strip() or rx
    port_hint = f' [{port_default}]' if port_default else ''
    port = input(f'Порт модема{port_hint}: ').strip() or port_default
    sections = re.findall(r'^\[(DMR Network [0-9]+)\]\s*$',
                          (root / 'etc' / RADIOS['dmrgateway']).read_text(), re.MULTILINE)
    return station_profile(callsign, dmr_id, rx, tx, port, getpass('Пароль QRA-XLX: '), sections)


def mcp_setup_files(root, profile):
    if not profile.get('complete_mcp_setup'):
        return {}
    path = root / 'data/etc' / MCP_CONFIG
    live = root / 'etc' / MCP_CONFIG
    if not path.is_file() or not live.is_file() or not os.path.samefile(path, live):
        raise ValueError('Дождитесь первого запуска Pi-Star MCP и проверьте /data')
    host = profile['ini']['mmdvmhost']
    general = host['General']
    duplex = general['Duplex']
    if duplex not in ('0', '1'):
        raise ValueError('Duplex должен быть 0 или 1')
    radio = {'duplex': duplex}
    for fields, keys in (
        (general, {'Callsign': 'callsign', 'Id': 'dmrId'}),
        (host.get('Modem', {}), {'RXFrequency': 'rxFrequency', 'TXFrequency': 'txFrequency'}),
    ):
        radio.update({target: fields[source] for source, target in keys.items() if source in fields})
    contents = path.read_text()
    if not re.search(r'^\[radio\]\s*$', contents, re.MULTILINE):
        contents = contents.rstrip('\n') + '\n\n[radio]\n'
    contents = patch_ini(contents, {'dashboard': {'setup_complete': '1'}, 'radio': radio})
    return {path: (contents.encode(), stat.S_IMODE(path.stat().st_mode))}


def prepare(root, profile, mode, wireguard_data=None):
    if not isinstance(profile, dict) or set(profile) - {'rx_only', 'wireguard', 'ini', 'lists', 'ping', 'speedtest', 'reboot', 'firewall', 'radio_after_mcp', 'complete_mcp_setup'}:
        raise ValueError('Неизвестные параметры профиля QRA')
    for name in ('rx_only', 'reboot', 'complete_mcp_setup'):
        if name in profile and not isinstance(profile[name], bool):
            raise ValueError(f'{name}: ожидается true или false')
    if profile.get('radio_after_mcp') not in (None, [], ['mmdvmhost', 'dmrgateway']):
        raise ValueError('radio_after_mcp поддерживает только пару MMDVMHost и DMRGateway')
    if profile.get('complete_mcp_setup'):
        # Older station profiles saved their local entry before QRA-Team's
        # directory was included. Use that entry only when the ID is unlisted.
        options = profile.setdefault('lists', {}).setdefault('dmr-ids', {'source': '/etc/mmdvmhost/DMRIds.dat'})
        options['extra'] = QRA_DMR_IDS
    lists = {kind: list_content(kind, options) for kind, options in profile.get('lists', {}).items()}
    changes = {root / STATE / 'lists' / LISTS[kind]: (data, 0o644) for kind, data in lists.items()}
    if profile.get('complete_mcp_setup'):
        changes.update(qra_gateway_hosts(root, profile, lists))
    for kind, relative in NATIVE_HOSTS.items():
        if kind not in lists or (kind == 'p25-local' and profile.get('rx_only')):
            continue
        live = root / 'etc' / relative
        persistent = root / 'data/etc' / relative
        if persistent.is_file() and live.is_file() and os.path.samefile(live, persistent):
            value = merge_native_hosts(persistent.read_text(), lists[kind])
            changes[persistent] = value, stat.S_IMODE(persistent.stat().st_mode)
    if {'dcs', 'dextra'}.intersection(lists):
        changes[root / STATE / 'dstar-hosts/DStar_Hosts.json'] = dstar_content(lists), 0o644
    if mode == 'refresh':
        return changes
    changes.update(radio_ini_files(root, profile))
    changes.update(mcp_setup_files(root, profile))
    if profile.get('wireguard') and not profile.get('rx_only'):
        if wireguard_data is None:
            wireguard_data = validate_wireguard(
                profile['wireguard'], qra_routes=profile.get('complete_mcp_setup', False))
        changes[root / STATE / 'wgP25.conf'] = wireguard_data, 0o600
    return changes


def radio_ini_files(root, profile):
    changes = {}
    radio_edits = json.loads(json.dumps(profile.get('ini', {})))
    for kind in profile.get('lists', {}):
        for radio, section, key in BINDINGS.get(kind, []):
            if (root / 'etc' / RADIOS[radio]).is_file():
                target = '/' + STATE + '/lists/' + LISTS[kind]
                radio_edits.setdefault(radio, {}).setdefault(section, {})[key] = target
    if {'dcs', 'dextra'}.intersection(profile.get('lists', {})) and (root / 'etc' / RADIOS['dstargateway']).is_file():
        radio_edits.setdefault('dstargateway', {}).setdefault('Hosts Files', {})['CustomHostsfiles'] = '/data/qra-beta/dstar-hosts/'
    for radio, edits in radio_edits.items():
        if profile.get('rx_only') and radio in TUNNEL_GATEWAYS:
            continue
        live = root / 'etc' / RADIOS[radio]
        target = root / 'data/etc' / RADIOS[radio]
        if live.is_symlink() or target.is_symlink() or not live.is_file() or not target.is_file() or not os.path.samefile(live, target):
            raise ValueError(f'{radio}: сначала настройте штатный сервис и проверьте bind mount /data')
        contents = patch_ini(target.read_text(), edits).encode()
        changes[target] = contents, stat.S_IMODE(target.stat().st_mode)
    return changes


def sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def write(path, data, mode, owner=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temp = Path(output.name)
        try:
            output.write(data)
            output.flush()
            if owner is not None:
                os.fchown(output.fileno(), *owner)
            os.fchmod(output.fileno(), mode)
            os.fsync(output.fileno())
            temp.replace(path)
            sync_directory(path.parent)
        finally:
            temp.unlink(missing_ok=True)


def digest(data):
    if data is None:
        return None
    return hashlib.sha256(data).hexdigest()


def current(path):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f'Ожидался обычный файл: {path}')
    return path.read_bytes() if path.exists() else None


def restore(record, backup):
    path = Path(record['path'])
    if record['before'] is None:
        path.unlink(missing_ok=True)
        sync_directory(path.parent)
    else:
        write(path, (backup / record['before']).read_bytes(), record['mode'], record['owner'])


def commit(state, changes, apply_runtime=None, owners=None):
    owners = owners or {}
    entries = []
    for path, (data, mode) in changes.items():
        previous = current(path)
        info = path.stat() if previous is not None else None
        if previous != data or not info or stat.S_IMODE(info.st_mode) != mode or (path in owners and owners[path] != (info.st_uid, info.st_gid)):
            entries.append((path, data, mode, previous, info))
    if not entries:
        return False
    backup_root = state / 'backups'
    backup_root.mkdir(mode=0o700, exist_ok=True)
    backup = Path(tempfile.mkdtemp(dir=backup_root))
    records = []
    for index, (path, data, mode, previous, info) in enumerate(entries):
        name = str(index) if info else None
        if name is not None:
            write(backup / name, previous, 0o600)
        records.append({'path': str(path), 'before': name, 'after': digest(data),
                        'mode': stat.S_IMODE(info.st_mode) if info else None,
                        'owner': [info.st_uid, info.st_gid] if info else None})
    write(backup / 'manifest.json', json.dumps(records).encode(), 0o600)
    write(state / 'pending', backup.name.encode(), 0o600)
    try:
        for record, (path, data, mode, previous, _) in zip(records, entries):
            if current(path) != previous:
                raise ValueError(f'Файл изменился во время применения: {path}')
            write(path, data, mode, owners.get(path, record['owner']))
        if apply_runtime:
            apply_runtime()
    except (OSError, ValueError, subprocess.SubprocessError):
        rollback(state, pending=True)
        raise
    pending = state / 'pending'
    pending.replace(state / 'last')
    sync_directory(state)
    return True


def rollback(state, pending=False, before_restore=None):
    pointer = state / ('pending' if pending else 'last')
    backup = state / 'backups' / pointer.read_text()
    records = json.loads((backup / 'manifest.json').read_text())
    for record in records:
        previous = (backup / record['before']).read_bytes() if record['before'] is not None else None
        actual = digest(current(Path(record['path'])))
        if actual not in (digest(previous), record['after']):
            raise ValueError(f"Откат остановлен: файл был изменён отдельно: {record['path']}")
    affected = {Path(record['path']) for record in records}
    if before_restore:
        before_restore(affected)
    for record in reversed(records):
        restore(record, backup)
    pointer.unlink()
    sync_directory(state)
    return affected


def active_services(profile):
    return {
        'qra-beta-firewall': bool(profile.get('firewall') and not profile.get('rx_only')),
        'qra-beta-wireguard': bool(profile.get('wireguard') and not profile.get('rx_only')),
        'qra-beta-speedtest': bool(profile.get('speedtest')),
        'qra-beta-radio': bool(profile.get('radio_after_mcp')),
    }


def firewall_rules(entries):
    rules = []
    for item in entries:
        if set(item) != {'direction', 'peer', 'protocol', 'port'}:
            raise ValueError('Firewall: требуется direction, peer, protocol и port')
        chain, address_option = {'input': ('INPUT', '-s'), 'output': ('OUTPUT', '-d')}[item['direction']]
        peer = ipaddress.IPv4Network(item['peer'], strict=False)
        protocol, port = item['protocol'], item['port']
        if peer.prefixlen != 32 or protocol not in ('tcp', 'udp') or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError('Firewall: допустимы только точный IPv4-адрес, TCP/UDP и один порт')
        rule = [chain, address_option, str(peer), '-p', protocol, '--dport', str(port),
                '-m', 'comment', '--comment', 'qra-beta', '-j', 'ACCEPT']
        if rule not in rules:
            rules.append(rule)
    return rules


def set_firewall(state, enabled):
    rules_path = state / 'firewall.json'
    for rule in load_profile(rules_path):
        cmd = ['iptables', '-w', '5']
        present = subprocess.run(cmd + ['-C', *rule], capture_output=True).returncode == 0
        if enabled and not present:
            subprocess.run(cmd + ['-I', *rule], check=True)
        elif not enabled and present:
            subprocess.run(cmd + ['-D', *rule], check=True)


def diagnostic_files(state, profile):
    changes = {}
    if active_services(profile)['qra-beta-firewall']:
        changes[state / 'firewall.json'] = json.dumps(firewall_rules(profile['firewall'])).encode(), 0o600
    speedtest = profile.get('speedtest')
    if speedtest:
        host, port = speedtest['host'], speedtest['port']
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]*', host) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError('Speedtest: неверный сервер или порт')
        config = dict(host=host, port=port, socket='/run/qra-beta-speedtest/agent.sock')
        changes[state / 'speedtest.json'] = json.dumps(config).encode(), 0o644
    ping = profile.get('ping')
    if ping:
        if not ping['url'].startswith('https://') or not Path(ping['token_file']).is_absolute():
            raise ValueError('Ping: требуется HTTPS и абсолютный путь к локальному токену')
        token_path = Path(ping['token_file'])
        if not token_path.is_file() or token_path.stat().st_mode & 0o077:
            raise ValueError('Ping: локальный файл токена должен иметь права 0600')
    return changes


def scheduled_cron(text, profile):
    rows = [line for line in text.splitlines() if not line.endswith('# qra-beta')]
    if profile.get('lists'):
        rows.append('12 * * * * /usr/bin/python3 /data/qra-beta/tools/qra_beta.py refresh # qra-beta')
    if profile.get('complete_mcp_setup'):
        rows.append('* * * * * /usr/bin/python3 /data/qra-beta/tools/qra_beta.py refresh-gateways # qra-beta')
    if profile.get('ping'):
        rows.append('42 * * * * /usr/bin/python3 /data/qra-beta/tools/qra_beta.py ping # qra-beta')
    if profile.get('reboot') and not any(re.search(r'(^|[ /])(reboot|shutdown)( |$)', row) for row in rows):
        rows.append('30 5 * * * /sbin/reboot # qra-beta')
    return '\n'.join(rows) + ('\n' if rows else '')


def run_ping(root, profile):
    ping = profile.get('ping')
    if not ping:
        return
    host_config = (root / 'etc' / RADIOS['mmdvmhost']).read_text()
    general = re.search(r'^\[General\]\s*\n([^\[]*)', host_config, re.MULTILINE)
    callsign = re.search(r'^Callsign=([A-Za-z0-9/-]+)\s*$', general[1], re.MULTILINE) if general else None
    if not callsign:
        print('Ping: позывной станции отсутствует')
        return
    callsigns = (root / STATE / 'lists' / LISTS['dmr-callsigns']).read_text().splitlines()
    if callsign[1].upper() not in {row.split(';')[1].strip().upper() for row in callsigns if ';' in row}:
        print('Ping: позывной отсутствует в базе DMR')
        return
    token = Path(ping['token_file']).read_text().strip()
    if not re.fullmatch(r'[A-Za-z0-9._~+/-]+=*', token):
        raise ValueError('Ping: недопустимый формат токена')
    payload = json.dumps(dict(callsign=callsign[1], version=f'Pi-Star-OS-{VERSION}'))
    subprocess.run(['curl', '-4', '-fsS', '--proto', '=https', '--max-time', '15',
                    '-H', '@-', '-H', 'Content-Type: application/json', '--data', payload,
                    '-o', '/dev/null', '--', ping['url']],
                   input=f'Authorization: Bearer {token}\n', text=True, check=True)
    print('Ping QRA отправлен')


def gateway_dependencies(root, profile):
    changes = {}
    marker = '# qra-beta wireguard'
    for service in sorted(TUNNEL_GATEWAYS):
        config = root / 'etc/conf.d' / service
        contents = config.read_text() if config.is_file() else ''
        updated = ''.join(line for line in contents.splitlines(keepends=True) if not line.rstrip().endswith(marker))
        if active_services(profile)['qra-beta-wireguard'] and (root / 'etc' / RADIOS[service]).is_file():
            if updated and not updated.endswith('\n'):
                updated += '\n'
            updated += 'rc_need="${rc_need:+$rc_need }qra-beta-wireguard" ' + marker + '\n'
        if contents != updated:
            changes[config] = updated.encode(), 0o644
    return changes


def slot_files(root, state, profile):
    source = Path(__file__).resolve().parent
    changes = {state / 'tools' / name: ((source / name).read_bytes(), 0o755) for name in TOOLS}
    logo = (source / QRA_LOGO).read_bytes()
    changes[state / 'tools' / QRA_LOGO] = logo, 0o644
    changes.update(mcp_branding_files(root, logo))
    for name in SERVICES:
        changes[root / 'etc/init.d' / name] = (source / name).read_bytes(), 0o755
    cron = root / 'etc/crontabs/root'
    old_cron = cron.read_text() if cron.is_file() else ''
    updated_cron = scheduled_cron(old_cron, profile)
    if old_cron != updated_cron:
        changes[cron] = updated_cron.encode(), 0o600
    changes.update(gateway_dependencies(root, profile))
    return changes


def mcp_branding_files(root, logo):
    binary = root / MCP_BINARY
    original = binary.read_bytes()
    checksum = digest(original)
    if checksum == MCP_BRANDED_SHA256:
        return {}
    if checksum not in (MCP_STOCK_SHA256, MCP_PREVIOUS_BRANDED_SHA256):
        print('QRA: другая сборка Pi-Star MCP, логотип оставлен без изменений', file=sys.stderr)
        return {}
    # Go embed stores a fixed-length string for this asset. The supplied PNG
    # includes an ancillary padding chunk to keep the executable layout intact.
    branded = original[:MCP_LOGO_START] + logo + original[MCP_LOGO_START + MCP_LOGO_SIZE:]
    if len(logo) != MCP_LOGO_SIZE or digest(branded) != MCP_BRANDED_SHA256:
        raise ValueError('Неверный файл логотипа QRA')
    return {binary: (branded, stat.S_IMODE(binary.stat().st_mode))}


def run_service(name, action, required=True):
    return subprocess.run(['rc-service', name, action], check=required,
                          stdout=None if required else subprocess.DEVNULL,
                          stderr=None if required else subprocess.DEVNULL).returncode == 0


def mcp_radio_pid(service, proc=Path('/proc')):
    names = {'mmdvmhost': 'MMDVM-Host', 'dmrgateway': 'DMRGateway'}
    for comm in proc.glob('[0-9]*/comm'):
        try:
            if comm.read_text().strip() != names[service]:
                continue
            status = (comm.parent / 'status').read_text()
            parent = next(line.split()[1] for line in status.splitlines() if line.startswith('PPid:'))
            if (proc / parent / 'comm').read_text().strip() == 'pistar-mcp':
                return int(comm.parent.name)
        except (OSError, StopIteration, ValueError):
            continue
    return None


def wait_for_mmdvm_link(port, native_only=False):
    listen_address = f'0100007F:{port:04X}'
    for _ in range(45):
        try:
            pid = mcp_radio_pid('mmdvmhost')
            if pid is None and not native_only:
                pid = int(Path('/run/mmdvmhost.pid').read_text())
            descriptors = Path(f'/proc/{pid}/fd')
            sockets = {os.readlink(fd) for fd in descriptors.iterdir() if fd.is_symlink()}
            rows = Path('/proc/net/udp').read_text().splitlines()[1:]
            for row in rows:
                fields = row.split()
                if fields[1] == listen_address and f'socket:[{fields[9]}]' in sockets:
                    return
        except (OSError, ValueError):
            pass
        time.sleep(1)
    raise ValueError('MMDVMHost не открыл локальный DMR-порт')


def mcp_log():
    path = Path('/var/log/messages')
    return path.read_text(errors='replace') if path.is_file() else ''


def wait_for_mcp(previous=''):
    for _ in range(90):
        text = mcp_log()
        if previous and text.startswith(previous):
            text = text[len(previous):]
        start = text.rfind('msg="Pi-Star dashboard starting"')
        if start >= 0 and 'startup sequence complete' in text[start:]:
            return
        time.sleep(1)
    raise ValueError('Pi-Star MCP не завершил загрузку радиоподсистемы')


def wait_for_xlx_dns():
    for _ in range(20):
        try:
            socket.getaddrinfo(QRA_XLX_HOST, 62030, socket.AF_INET, socket.SOCK_DGRAM)
            return
        except socket.gaierror:
            time.sleep(1)
    print('QRA: IPv4 DNS для XLX недоступен. Проверьте сеть и перезапустите qra-beta-radio.', file=sys.stderr)


def start_radio(profile, enabled):
    supported = ['mmdvmhost', 'dmrgateway']
    services = profile.get('radio_after_mcp', []) if enabled else supported
    if services != supported:
        raise ValueError('Радиослужбы QRA не заданы')
    if not enabled:
        for name in reversed(services):
            if not mcp_radio_pid(name) and run_service(name, 'status', required=False):
                run_service(name, 'stop')
        return
    wait_for_mcp()
    root = Path('/')
    settings = configparser.ConfigParser(interpolation=None, strict=False)
    settings.read(root / 'etc' / MCP_CONFIG)
    if any(settings.getboolean('radio', mode, fallback=False) for mode in ('ysfEnable', 'nxdnEnable', 'p25Enable')):
        return
    fields = {name: profile['ini'][name] for name in services if name in profile.get('ini', {})}
    radio_profile = {'ini': fields, 'lists': {
        kind: {} for kind in ('xlx', 'dmr-ids') if kind in profile.get('lists', {})
    }}
    changes = radio_ini_files(root, radio_profile)
    owners = private_gateway_owner(root, radio_profile, changes)
    for path, (data, mode) in changes.items():
        info = path.stat()
        owner = owners.get(path, (info.st_uid, info.st_gid))
        if path.read_bytes() != data or mode != stat.S_IMODE(info.st_mode) or owner != (info.st_uid, info.st_gid):
            write(path, data, mode, owner)
    started = []
    try:
        for name in services:
            if name == 'mmdvmhost' and profile.get('complete_mcp_setup'):
                section = fields[name].get('DMR Network', {})
                wait_for_mmdvm_link(int(section.get('LocalPort', '62032')), native_only=True)
                continue
            if name == 'dmrgateway' and profile.get('complete_mcp_setup'):
                wait_for_xlx_dns()
            if not mcp_radio_pid(name) and not run_service(name, 'status', required=False):
                run_service(name, 'zap')
                run_service(name, 'start')
                started.append(name)
            if name == 'mmdvmhost':
                section = profile.get('ini', {}).get(name, {}).get('DMR Network', {})
                wait_for_mmdvm_link(int(section.get('LocalPort', '62032')))
        time.sleep(2)
        for name in services:
            if not mcp_radio_pid(name):
                run_service(name, 'status')
    except (OSError, ValueError, subprocess.SubprocessError):
        for name in reversed(started):
            run_service(name, 'stop', required=False)
        raise


def check_speedtest():
    path = '/run/qra-beta-speedtest/agent.sock'
    for _ in range(20):
        try:
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(0.5)
                client.connect(path)
                client.sendall(b'{"action":"state"}\n')
                with client.makefile('rb') as reply:
                    if json.loads(reply.readline())['server'] == 'QRA-XLX':
                        return
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(0.25)
    raise ValueError('QRA Speedtest не отвечает на локальном Unix-сокете')


def runtime(profile, changes, restart_all=False):
    restart_mcp = {Path('/data/etc') / MCP_CONFIG, Path('/') / MCP_BINARY}
    if profile.get('complete_mcp_setup'):
        restart_mcp.update((Path('/data/etc') / RADIOS['mmdvmhost'], Path('/') / STATE / 'lists' / LISTS['dmr-ids']))
    if restart_mcp.intersection(changes):
        if run_service('qra-beta-radio', 'status', required=False):
            run_service('qra-beta-radio', 'stop')
        previous = mcp_log()
        run_service('pistar-mcp', 'restart')
        wait_for_mcp(previous)
    for name, enabled in active_services(profile).items():
        service = Path('/etc/init.d') / name
        registered = (Path('/etc/runlevels/default') / name).is_symlink()
        if not service.is_file():
            if registered:
                (Path('/etc/runlevels/default') / name).unlink()
            continue
        running = run_service(name, 'status', required=False)
        if enabled:
            if not registered:
                subprocess.run(['rc-update', 'add', name, 'default'], check=True)
            if not running:
                subprocess.run(['rc-service', '--ifcrashed', name, 'zap'], check=True)
                run_service(name, 'start')
            elif restart_all or (SERVICE_FILES[name] | {name}).intersection(path.name for path in changes):
                run_service(name, 'restart')
            if name == 'qra-beta-speedtest':
                check_speedtest()
        else:
            if running:
                run_service(name, 'stop')
            if registered:
                subprocess.run(['rc-update', 'del', name, 'default'], check=True)
    if any(str(path) == '/etc/crontabs/root' for path in changes) and run_service('crond', 'status', required=False):
        run_service('crond', 'reload', required=False)
    for service, relative in RADIOS.items():
        affected = {Path('/data/etc') / relative, Path('/etc/conf.d') / service}
        owned_by_mcp = service in ('mmdvmhost', 'dmrgateway') and mcp_radio_pid(service)
        if affected.intersection(changes) and not owned_by_mcp and run_service(service, 'status', required=False):
            run_service(service, 'restart')


def private_gateway_owner(root, profile, changes):
    sections = profile.get('ini', {}).get('dmrgateway', {})
    if not any('Password' in fields for fields in sections.values()):
        return {}
    path = root / 'data/etc' / RADIOS['dmrgateway']
    try:
        group = grp.getgrnam('dmr')
    except KeyError:
        subprocess.run(['addgroup', '-S', 'dmr'], check=True)
        group = grp.getgrnam('dmr')
    data, _ = changes[path]
    changes[path] = data, 0o640
    return {path: (0, group.gr_gid)}


def load_profile(path):
    return json.loads(path.read_text()) if path.is_file() else {}


def install_packages(packages):
    missing = [pkg for pkg in packages if subprocess.run(['apk', 'info', '-e', pkg],
                stdout=subprocess.DEVNULL).returncode]
    if missing:
        subprocess.run(['apk', 'add', '--no-cache', *missing], check=True)


def enable_wireguard(state, journal, source):
    installed = state / 'profile.json'
    profile = load_profile(installed)
    if not profile:
        raise ValueError('Сначала запустите обычную установку QRA')
    if profile.get('rx_only'):
        raise ValueError('Профиль RX-only отключает туннель')
    path = state / 'wgP25.conf'
    config = validate_wireguard(source, qra_routes=True)
    profile['wireguard'] = str(path)
    changes = {path: (config, 0o600), installed: (json.dumps(profile, indent=2).encode(), 0o600)}
    service = 'qra-beta-wireguard'
    running = run_service(service, 'status', required=False)
    changed = current(path) != config
    install_packages(('wireguard-tools-wg-quick', 'iproute2'))

    def apply():
        if changed and running:
            run_service(service, 'restart')
        elif not running:
            run_service(service, 'start')

    try:
        if not commit(journal, changes, apply):
            apply()
    except (OSError, ValueError, subprocess.SubprocessError):
        if running and not run_service(service, 'status', required=False):
            run_service(service, 'start', required=False)
        raise
    subprocess.run(['rc-update', 'add', service, 'default'], check=True)
    print('Туннель QRA включён, маршруты P25 и YSF сохранены')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=('setup', 'check', 'apply', 'refresh', 'refresh-gateways', 'wireguard',
                                         'rollback', 'ping', 'firewall-start', 'firewall-stop', 'radio-start', 'radio-stop'))
    parser.add_argument('profile', type=Path, nargs='?')
    args = parser.parse_args()
    root = Path('/')
    try:
        release(root)
        state = root / STATE
        if args.mode == 'check':
            profile = load_profile(args.profile or state / 'profile.json')
            if args.profile and not args.profile.is_file():
                raise ValueError('Указанный файл профиля отсутствует')
            diagnostics = diagnostic_files(state, profile)
            for path in prepare(root, profile, 'apply') | diagnostics:
                print(f'Проверен файл {path}')
            for radio, sections in profile.get('ini', {}).items():
                if profile.get('rx_only') and radio in TUNNEL_GATEWAYS:
                    continue
                for section, fields in sections.items():
                    print(f'{radio} [{section}]: {", ".join(fields)}')
            return 0
        if os.geteuid() != 0 or not os.path.ismount('/data'):
            raise ValueError('Требуются root и смонтированный /data')
        if args.mode.startswith('radio-'):
            start_radio(load_profile(state / 'profile.json'), args.mode == 'radio-start')
            return 0
        if args.mode.startswith('firewall-'):
            set_firewall(state, args.mode == 'firewall-start')
            return 0
        os.umask(0o022)
        state.mkdir(mode=0o755, exist_ok=True)
        if state.is_symlink() or state.stat().st_uid != 0:
            raise ValueError('Каталог состояния QRA должен принадлежать root')
        state.chmod(0o755)
        with (state / 'lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            device = root.stat().st_dev
            journal = state / f'slot-{os.major(device)}-{os.minor(device)}'
            journal.mkdir(mode=0o700, exist_ok=True)
            if (journal / 'pending').is_file():
                rollback(journal, pending=True)
            installed_profile = state / 'profile.json'
            if args.mode == 'wireguard':
                if not args.profile:
                    raise ValueError('Укажите путь к выданной конфигурации WireGuard QRA')
                enable_wireguard(state, journal, args.profile)
                return 0
            if args.mode == 'refresh-gateways':
                profile = load_profile(installed_profile)
                if profile.get('complete_mcp_setup'):
                    for path, (data, permissions) in qra_gateway_hosts(root, profile).items():
                        if current(path) != data:
                            write(path, data, permissions)
                return 0
            if args.mode == 'rollback':
                if not (journal / 'last').is_file():
                    raise ValueError('Для текущего системного раздела нет резервной копии QRA')
                def stop_before_restore(affected):
                    for name in reversed(SERVICES):
                        service_paths = {name, *SERVICE_FILES[name]}
                        if service_paths.intersection(path.name for path in affected) and run_service(name, 'status', required=False):
                            run_service(name, 'stop')

                restored = rollback(journal, before_restore=stop_before_restore)
                runtime(load_profile(installed_profile), restored)
                print('Файлы QRA восстановлены')
                return 0
            wireguard_data = None
            if args.mode == 'setup' or (args.mode == 'apply' and not args.profile and not installed_profile.is_file()):
                profile = ask_station(root)
                args.mode = 'apply'
                wireguard_data = setup_wireguard(profile, state / 'wgP25.conf', load_profile(installed_profile))
            else:
                profile_path = args.profile or installed_profile
                profile = json.loads(profile_path.read_text())
            if args.mode == 'ping':
                run_ping(root, profile)
                return 0
            changes = prepare(root, profile, args.mode, wireguard_data)
            owners = {}
            if args.mode == 'apply':
                owners = private_gateway_owner(root, profile, changes)
                changes.update(diagnostic_files(state, profile))
                changes.update(slot_files(root, state, profile))
                changes[installed_profile] = (json.dumps(profile, indent=2).encode(), 0o600)
                packages = []
                if active_services(profile)['qra-beta-firewall']:
                    packages.append('iptables')
                if active_services(profile)['qra-beta-speedtest']:
                    packages.append('iperf3')
                if active_services(profile)['qra-beta-wireguard']:
                    packages.extend(('wireguard-tools-wg-quick', 'iproute2'))
                install_packages(packages)
            changed_paths = {path for path, (data, permissions) in changes.items() if current(path) != data}
            if args.mode == 'apply':
                for name, config in (('qra-beta-firewall', 'firewall.json'), ('qra-beta-wireguard', 'wgP25.conf')):
                    if state / config in changed_paths and run_service(name, 'status', required=False):
                        run_service(name, 'stop')
            apply_runtime = None
            if args.mode == 'apply':
                def apply_runtime():
                    try:
                        runtime(profile, changed_paths)
                    except (OSError, ValueError, subprocess.SubprocessError):
                        for name in reversed(SERVICES):
                            if run_service(name, 'status', required=False):
                                run_service(name, 'stop', required=False)
                        raise

            try:
                changed = commit(journal, changes, apply_runtime, owners)
            except (OSError, ValueError, subprocess.SubprocessError):
                if args.mode == 'apply':
                    runtime(load_profile(installed_profile), changed_paths, restart_all=True)
                raise
            if args.mode == 'apply' and not changed:
                apply_runtime()
            if changed:
                for path in changed_paths:
                    print(f'Обновлён файл {path}')
            else:
                print('Настройки QRA уже применены')
    except (KeyError, TypeError, AttributeError, OSError, ValueError, EOFError, subprocess.SubprocessError) as error:
        if isinstance(error, subprocess.CalledProcessError):
            operation = Path(error.cmd[0]).name
            print(f'QRA: {operation} завершилась с кодом {error.returncode}', file=sys.stderr)
        else:
            print(f'QRA: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
