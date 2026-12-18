"""
Echo server using LwIP sockets and threads.

Runs on Linux, and requires either root or CAP_NET_ADMIN.

This script will create a new tun interface and connect it to an LwIP instance.
The tun end has IP addresses 10.11.12.1 and fd76:26ab:c037::1.
LwIP end has IP addresses 10.11.12.2 and fd76:26ab:c037::2.

LwIP handles pings automatically.
This python script then runs echo servers for both IPv4 and IPv6 addresses,
both TCP and UDP, on port 12345.
"""

import fcntl
import socket
import struct
import subprocess
import time
import threading
from typing import BinaryIO

import lwip
import lwip.netif.driver


LINUX_IFF_TUN = 0x0001
LINUX_IFF_NO_PI = 0x1000
LINUX_TUNSETIFF = 0x400454CA


def open_tun(name: bytes = rb'tun%d') -> tuple[BinaryIO, bytes]:
    tun = open('/dev/net/tun', 'r+b', buffering=0)
    flags = LINUX_IFF_TUN | LINUX_IFF_NO_PI
    ifs = struct.pack('16sH', name, flags)
    ifs = fcntl.ioctl(tun, LINUX_TUNSETIFF, ifs)
    opened_name = struct.unpack('16sH', ifs)[0].rstrip(b'\0')
    return tun, opened_name


class TunNetifDriver(lwip.netif.driver.NetifDriver):
    def __init__(self, tun_file_object: BinaryIO) -> None:
        self._tun = tun_file_object
        self._netif: lwip.netif.Netif | None = None
        self._read_thread = threading.Thread(target=self._read_from_tun, name='read_thread', daemon=True)
        self._read_thread.start()
    
    def lwip_on_init(self, netif):
        self._netif = netif
        return lwip.defs.ErrorCode.ERR_OK
    
    def _read_from_tun(self):
        while True:
            data = self._tun.read(4096)
            if not data:
                break
            if self._netif is not None:
                self._netif.input(data)
    
    def lwip_on_output(self, payload: bytes, dst_ip: bytes):
        self._tun.write(payload)
        return lwip.defs.ErrorCode.ERR_OK
    
    def lwip_on_output_ip6(self, payload: bytes, dst_ip: bytes, zone: int):
        self._tun.write(payload)
        return lwip.defs.ErrorCode.ERR_OK


def datagram_echo_server(s: lwip.Socket):
    while True:
        data, peer_addr = s.recvfrom(4096)
        s.sendto(data, peer_addr)


def stream_echo(s: lwip.Socket):
    while True:
        data = s.recv(4096)
        if not data:
            s.shutdown(socket.SHUT_RDWR)
            s.close()
            break
        s.sendall(data)


def stream_echo_server(listen_socket: lwip.Socket):
    listen_socket.listen()
    while True:
        accepted_sock, addr = listen_socket.accept()
        echo_thread = threading.Thread(
            target=stream_echo,
            args=(accepted_sock,),
            daemon=True,
        )
        echo_thread.start()


def main():
    tun, tun_name = open_tun()
    tun_name = tun_name.decode('ascii')
    print('tun name:', tun_name)
    subprocess.run(['ip', 'addr', 'add', '10.11.12.1/24', 'dev', tun_name])
    subprocess.run(['ip', 'addr', 'add', 'fd76:26ab:c037::1/64', 'dev', tun_name])
    subprocess.run(['ip', 'link', 'set', tun_name, 'up'])

    lwip_inst = lwip.LwIP()
    driver = TunNetifDriver(tun)
    netif = lwip_inst.create_netif(driver)
    netif.hwaddr = bytes.fromhex('da613e93eb49')
    netif.add('10.11.12.2', '255.255.255.0', '0.0.0.0')
    netif.create_ip6_linklocal_address()
    netif.add_ipv6_address('fd76:26ab:c037::2')
    netif.set_up()
    netif.set_link_up()

    udp_v4_socket = lwip_inst.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp_v4_socket.bind(('10.11.12.2', 12345))
    udp_v4_thread = threading.Thread(
        target=datagram_echo_server,
        args=(udp_v4_socket,),
        name='udp v4 thread',
        daemon=True,
    )
    udp_v4_thread.start()

    udp_v6_socket = lwip_inst.socket(socket.AF_INET6, socket.SOCK_DGRAM)
    udp_v6_socket.bind(('fd76:26ab:c037::2', 12345, 0, 0))
    udp_v6_thread = threading.Thread(
        target=datagram_echo_server,
        args=(udp_v6_socket,),
        name='udp v6 thread',
        daemon=True,
    )
    udp_v6_thread.start()

    tcp_v4_listen_sock = lwip_inst.socket(socket.AF_INET, socket.SOCK_STREAM)
    tcp_v4_listen_sock.bind(('10.11.12.2', 12345))
    tcp_v4_thread = threading.Thread(
        target=stream_echo_server,
        args=(tcp_v4_listen_sock,),
        name='tcp v4 thread',
        daemon=True,
    )
    tcp_v4_thread.start()

    tcp_v6_listen_sock = lwip_inst.socket(socket.AF_INET6, socket.SOCK_STREAM)
    tcp_v6_listen_sock.bind(('fd76:26ab:c037::2', 12345, 0, 0))
    tcp_v6_thread = threading.Thread(
        target=stream_echo_server,
        args=(tcp_v6_listen_sock,),
        name='tcp v6 thread',
        daemon=True,
    )
    tcp_v6_thread.start()

    try:
        while True:
            time.sleep(60)
    finally:
        udp_v4_socket.close()
        time.sleep(0.1)
        udp_v6_socket.close()
        time.sleep(0.1)
        tcp_v4_listen_sock.close()
        time.sleep(0.1)
        tcp_v6_listen_sock.close()
        time.sleep(0.1)
        netif.set_link_down()
        netif.set_down()


if __name__ == '__main__':
    main()