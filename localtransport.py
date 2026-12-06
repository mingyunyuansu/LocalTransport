#!/usr/bin/env python3
"""在同一局域网发现接收端，发送文件或目录。"""

import argparse
import ipaddress
import json
import os
import platform
import socket
import stat
import subprocess
import sys
import threading
import time
import uuid
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path


PROTOCOL = "LocalTransport/1"
QUERY = (PROTOCOL + " discover").encode("ascii")
DISCOVERY_GROUP = "239.255.54.21"
PORT = 54321
MIB = 1024 * 1024


@dataclass
class Device:
    name: str
    system: str
    model: str
    ip: str
    local: bool = False

    def __str__(self):
        info = " · ".join(filter(None, (self.system, self.model, self.ip)))
        return f"{self.name}  ({info})" + ("  [本机]" if self.local else "")


def device_info(name):
    system = platform.system()
    model = platform.machine()
    try:
        if system == "Darwin":
            report = subprocess.check_output(
                ["/usr/sbin/system_profiler", "-json", "SPHardwareDataType"], timeout=3
            )
            hardware = json.loads(report)["SPHardwareDataType"][0]
            model = " · ".join(filter(None, (hardware.get("machine_name"), hardware.get("chip_type"))))
        elif system == "Linux":
            for path in ("/sys/class/dmi/id/product_name", "/proc/device-tree/model"):
                if Path(path).is_file():
                    model = Path(path).read_text().strip("\x00\n ")
                    break
        elif system == "Windows":
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS") as key:
                model = winreg.QueryValueEx(key, "SystemProductName")[0]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError):
        pass
    os_name = "macOS " + platform.mac_ver()[0] if system == "Darwin" else f"{system} {platform.release()}"
    return dict(app=PROTOCOL, id=uuid.uuid4().hex, name=name, system=os_name, model=model or platform.machine())


def advertise(udp, info):
    reply = json.dumps(info).encode()
    while True:
        try:
            query, address = udp.recvfrom(2048)
        except OSError:
            return
        if query == QUERY:
            with suppress(OSError):
                udp.sendto(reply, address)


def discover(port):
    found = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        udp.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        for _ in range(2):
            for host in (DISCOVERY_GROUP, "255.255.255.255", "127.0.0.1"):
                with suppress(OSError):
                    udp.sendto(QUERY, (host, port))
            deadline = time.monotonic() + 0.55
            while (remaining := deadline - time.monotonic()) > 0:
                udp.settimeout(remaining)
                try:
                    packet, (ip, _) = udp.recvfrom(4096)
                except socket.timeout:
                    break
                except ConnectionResetError:  # Windows can report a closed UDP port.
                    continue
                try:
                    msg = json.loads(packet)
                    if msg["app"] != PROTOCOL or not all(
                        isinstance(msg[key], str) for key in ("id", "name", "system", "model")
                    ):
                        continue
                except (ValueError, KeyError, TypeError, RecursionError):
                    continue
                device = found.setdefault(msg["id"], Device(msg["name"], msg["system"], msg["model"], ip))
                if ip.startswith("127."):
                    device.local = True
                else:
                    device.ip = ip
    return sorted(found.values(), key=lambda dev: (dev.name.casefold(), dev.ip))


def show_devices(devices):
    for i, device in enumerate(devices, 1):
        print(f"  {i}. {device}")


def choose_target(target, port):
    if target:
        with suppress(ipaddress.AddressValueError):
            return str(ipaddress.IPv4Address(target))
    devices = discover(port)
    if target:
        choices = [dev for dev in devices if dev.name.casefold() == target.casefold()]
    else:
        choices = [dev for dev in devices if not dev.local]
    if len(choices) == 1:
        print(f"接收设备  {choices[0]}", flush=True)
        return choices[0].ip
    if not choices:
        raise ValueError("未找到目标设备。请在对方电脑运行 receive，或用 --to 指定对方 IPv4 地址。")
    show_devices(choices)
    if sys.stdin.isatty():
        answer = input("选择接收设备编号 > ").strip()
        if answer.isdecimal() and 1 <= int(answer) <= len(choices):
            return choices[int(answer) - 1].ip
    raise ValueError("请用 --to 指定列表中的设备 IP。")


def write_message(sock, message):
    sock.sendall(json.dumps(message, ensure_ascii=True).encode("ascii") + b"\n")


def read_message(reader):
    line = reader.readline(65537)
    if not line:
        raise EOFError("对方已断开连接")
    if len(line) > 65536 or not line.endswith(b"\n"):
        raise ValueError("传输消息过长或不完整")
    message = json.loads(line)
    if not isinstance(message, dict):
        raise ValueError("无效的传输消息")
    return message


def await_ok(reader):
    response = read_message(reader)
    if response.get("ok") is not True:
        raise ValueError(response.get("error", "接收端未确认传输"))


def file_tree(path):
    info = path.lstat()
    if stat.S_ISREG(info.st_mode):
        yield path, info.st_size
    elif stat.S_ISDIR(info.st_mode) and not is_junction(info):
        yield path, None
        for child in path.iterdir():
            yield from file_tree(child)
    else:
        print(f"跳过链接或特殊文件  {path}", file=sys.stderr)


def is_junction(info):
    return getattr(info, "st_reparse_tag", None) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)


def send_file(sock, path, size, buffer):
    sent = 0
    started = last = time.monotonic()
    interactive = sys.stderr.isatty()
    prefix = "\r" if interactive else ""

    def show_progress(percent, now, end):
        elapsed = now - started
        speed = sent / MIB / elapsed if elapsed else 0.0
        print(f"{prefix}{path.name}  {percent:3d}%  {speed:7.1f} MiB/s",
              end=end, file=sys.stderr, flush=True)

    with path.open("rb") as src:
        if interactive and size:
            show_progress(0, started, end="")
        while sent < size:
            if hasattr(os, "sendfile"):
                count = sock.sendfile(src, offset=sent, count=min(size - sent, 8 * MIB))
            else:
                count = src.readinto(buffer[:min(size - sent, len(buffer))])
                sock.sendall(buffer[:count])
            if not count:
                raise EOFError(f"源文件在发送途中缩短了  {path}")
            sent += count
            now = time.monotonic()
            if interactive and sent < size and now - last >= 0.5:
                show_progress(sent * 100 // size, now, end="")
                last = now
    show_progress(100, time.monotonic(), end="\n")


def send(root, host, port):
    started = time.monotonic()
    # Snapshot names before the receiver creates any files on a shared volume.
    entries = list(file_tree(root))
    total = files = 0
    buffer = memoryview(bytearray(MIB))
    with socket.create_connection((host, port), timeout=5) as sock, sock.makefile("rb") as reader:
        sock.settimeout(120)
        write_message(sock, {"app": PROTOCOL, "name": root.name})
        await_ok(reader)
        for path, size in entries:
            write_message(sock, {"path": path.relative_to(root.parent).as_posix(), "size": size})
            if size is not None:
                send_file(sock, path, size, buffer)
                files += 1
                total += size
        write_message(sock, {"done": True})
        await_ok(reader)
    elapsed = time.monotonic() - started
    print(f"对方已收妥  {root.name}  ·  {files} 个文件，{total / MIB:.1f} MiB，"
          f"{elapsed:.2f} 秒，{total / MIB / elapsed:.1f} MiB/s", flush=True)


def safe_component(name):
    if not isinstance(name, str) or not name or name in (".", ".."):
        return False
    if "/" in name or "\0" in name:
        return False
    if os.name == "nt":
        from pathlib import PureWindowsPath
        if "\\" in name or ":" in name or name.endswith((".", " ")):
            return False
        return not (os.path.isreserved(name) if hasattr(os.path, "isreserved")
                    else PureWindowsPath(name).is_reserved())
    return True


def receive_file(reader, path, size, buffer):
    incomplete = None
    try:
        with path.open("xb") as dst:
            incomplete = os.fstat(dst.fileno())
            while size:
                count = reader.readinto(buffer[:min(size, len(buffer))])
                if not count:
                    raise EOFError("文件未收完，对方已断开")
                dst.write(buffer[:count])
                size -= count
        incomplete = None
    finally:
        if incomplete is not None:
            # The visible file may have been moved or replaced during reception.
            with suppress(FileNotFoundError):
                if os.path.samestat(incomplete, path.lstat()):
                    path.unlink()


def receive_one(sock, output):
    buffer = memoryview(bytearray(MIB))
    with sock.makefile("rb") as reader:
        hello = read_message(reader)
        name = hello.get("name")
        if hello.get("app") != PROTOCOL or not safe_component(name):
            raise ValueError("不兼容的发送端或无效的文件名")
        dest = output / name
        if os.path.lexists(dest):
            raise FileExistsError(f"目标已存在  {dest.name}")
        write_message(sock, {"ok": True})
        entry = read_message(reader)
        if entry.get("path") != name:
            raise ValueError("首项应为顶层文件或目录")
        while True:
            rel = entry.get("path")
            parts = rel.split("/") if isinstance(rel, str) else []
            if not parts or parts[0] != name or not all(map(safe_component, parts)):
                raise ValueError("无效的相对路径")
            path = output.joinpath(*parts)
            if path.parent.resolve(strict=True) != path.parent:
                raise ValueError("接收路径包含目录链接")
            size = entry["size"]
            if size is None:
                path.mkdir()
            elif type(size) is int and size >= 0:
                receive_file(reader, path, size, buffer)
                if path != dest:
                    print(f"已收完  {path}", flush=True)
            else:
                raise ValueError("无效的文件长度")
            entry = read_message(reader)
            if entry.get("done") is True:
                break
        write_message(sock, {"ok": True})
        print(f"已收到  {dest}", flush=True)


def receive(output, name, port):
    output = output.expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    info = device_info(name)
    with socket.socket() as tcp, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        if os.name != "nt":
            tcp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        tcp.bind(("", port))
        udp.bind(("", port))
        with suppress(OSError):
            membership = socket.inet_aton(DISCOVERY_GROUP) + socket.inet_aton("0.0.0.0")
            udp.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
        tcp.listen()
        threading.Thread(target=advertise, args=(udp, info), daemon=True).start()
        ip = "127.0.0.1"
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route, suppress(OSError):
            route.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            route.connect(("255.255.255.255", port))
            ip = route.getsockname()[0]
        print(f"接收端  {Device(name, info['system'], info['model'], ip)}\n"
              f"保存到  {output}  ·  端口 {port}  ·  按 Ctrl+C 停止", flush=True)
        while True:
            conn, peer = tcp.accept()
            with conn:
                conn.settimeout(120)
                try:
                    receive_one(conn, output)
                except (OSError, ValueError, EOFError, KeyError, RecursionError) as exc:
                    with suppress(OSError):
                        write_message(conn, {"error": str(exc)})
                    print(f"来自 {peer[0]} 的传输失败  {exc}", file=sys.stderr, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    recv = commands.add_parser("receive", aliases=["recv"], help="启动接收端")
    recv.add_argument("directory", nargs="?", type=Path, default=Path.home() / "Downloads" / "LocalTransport",
                      help="保存位置，默认 ~/Downloads/LocalTransport")
    recv.add_argument("--name", default=socket.gethostname(), help="设备列表显示的名字")
    devices = commands.add_parser("devices", help="列出同网在线接收端")
    sender = commands.add_parser("send", help="发送文件或目录")
    sender.add_argument("paths", nargs="+", type=Path, help="一个或多个文件或目录")
    sender.add_argument("-t", "--to", help="接收设备名称或 IPv4 地址")
    for cmd in (recv, devices, sender):
        cmd.add_argument("--port", type=int, default=PORT, help=f"TCP/UDP 端口，默认 {PORT}")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("端口应在 1 到 65535 之间")
    if args.command in ("receive", "recv"):
        receive(args.directory, args.name, args.port)
    elif args.command == "devices":
        found = discover(args.port)
        if found:
            show_devices(found)
        else:
            print("未发现接收设备。请在对方电脑运行 receive，或用 send 文件 --to 对方IP 直连。")
    else:
        paths = [Path(os.path.abspath(path.expanduser())) for path in args.paths]
        for path in paths:
            info = path.lstat()
            if not path.name or is_junction(info) or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                raise ValueError(f"请选择普通文件或目录  {path}")
        host = choose_target(args.to, args.port)
        for path in paths:
            send(path, host, args.port)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n已停止。", file=sys.stderr)
        sys.exit(130)
    except (OSError, ValueError, EOFError) as error:
        sys.exit(f"传输失败  {error}")
