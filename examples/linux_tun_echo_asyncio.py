"""
Echo server using LwIP + asyncio.

Runs on Linux, and requires either root or CAP_NET_ADMIN.

This script will create a new tun interface and connect it to an LwIP instance.
The tun end has IP addresses 10.11.12.1 and fd76:26ab:c037::1.
LwIP end has IP addresses 10.11.12.2 and fd76:26ab:c037::2.

LwIP handles pings automatically.
This python script then runs echo servers for both IPv4 and IPv6 addresses,
both TCP and UDP, on port 12345.
"""

import asyncio
import fcntl
import logging
import os
import struct
import threading
from typing import Any, BinaryIO

import lwip
import lwip.asyncio
import lwip.defs
import lwip.netif
import lwip.netif.driver


LINUX_IFF_TUN = 0x0001
LINUX_IFF_NO_PI = 0x1000
LINUX_TUNSETIFF = 0x400454CA


def open_tun(name: bytes = rb'tun%d', blocking=True) -> tuple[BinaryIO, bytes]:
    tun = open('/dev/net/tun', 'r+b', buffering=0)
    flags = LINUX_IFF_TUN | LINUX_IFF_NO_PI
    ifs = struct.pack('16sH', name, flags)
    ifs = fcntl.ioctl(tun, LINUX_TUNSETIFF, ifs)
    opened_name = struct.unpack('16sH', ifs)[0].rstrip(b'\0')
    if not blocking:
        o_flags = fcntl.fcntl(tun, fcntl.F_GETFL)
        o_flags |= os.O_NONBLOCK
        fcntl.fcntl(tun, fcntl.F_SETFL, o_flags)
    return tun, opened_name


class AsyncTunNetifDriver(lwip.netif.driver.NetifDriver):
    """
    Use native asyncio event loop to read from the tun object.
    """
    def __init__(self, tun_file_object: BinaryIO) -> None:
        self._tun = tun_file_object
        self._netif: lwip.netif.Netif | None = None
    
    def _loop_reader_callback(self):
        while True:
            try:
                data = self._tun.read(4096)
            except BlockingIOError:
                return
            if not data:
                return
            if self._netif is not None:
                self._netif.input(data)
    
    def lwip_on_init(self, netif):
        self._netif = netif
        loop = asyncio.get_running_loop()
        loop.add_reader(self._tun, self._loop_reader_callback)
        return lwip.defs.ErrorCode.ERR_OK
    
    def lwip_on_output(self, payload: bytes, dst_ip: bytes):
        self._tun.write(payload)
        return lwip.defs.ErrorCode.ERR_OK
    
    def lwip_on_output_ip6(self, payload: bytes, dst_ip: bytes, zone: int):
        self._tun.write(payload)
        return lwip.defs.ErrorCode.ERR_OK
    
    def remove_readers(self):
        loop = asyncio.get_running_loop()
        loop.remove_reader(self._tun)


class DatagramEchoClientProtocol(asyncio.DatagramProtocol):
    logger = logging.getLogger('echo.dgram')

    def __init__(self) -> None:
        self._transport: asyncio.DatagramTransport | None = None
        self._closed = asyncio.Event()
    
    def connection_made(self, transport: asyncio.DatagramTransport) -> None:
        self.logger.info('Connection made')
        self._transport = transport
    
    def datagram_received(self, data: bytes, addr: tuple[str | Any, int]) -> None:
        self.logger.info('Datagram received from %r: %r', addr, data)
        self._transport.sendto(data, addr)
    
    def error_received(self, exc: Exception) -> None:
        self.logger.info('Error received: %r', exc)
    
    def connection_lost(self, exc: Exception | None) -> None:
        self.logger.info('Connection lost, exception: %r', exc)
        self._closed.set()

    async def wait_closed(self):
        await self._closed.wait()


async def amain():
    """
    This is the main coroutine that runs on the main native asyncio loop in the main thread.
    """
    tun, tun_name = open_tun(blocking=False)
    tun_name = tun_name.decode('ascii')
    logging.info('tun interface %r created', tun_name)
    await (await asyncio.create_subprocess_exec('ip', 'addr', 'add', '10.11.12.1/24', 'dev', tun_name)).wait()
    await (await asyncio.create_subprocess_exec('ip', 'addr', 'add', 'fd76:26ab:c037::1/64', 'dev', tun_name)).wait()
    await (await asyncio.create_subprocess_exec('ip', 'link', 'set', tun_name, 'up')).wait()
    logging.info('tun interface configured')

    lwip_inst = lwip.LwIP()
    driver = AsyncTunNetifDriver(tun)
    netif = lwip_inst.create_netif(driver)
    netif.hwaddr = bytes.fromhex('da613e93eb49')
    netif.add('10.11.12.2', '255.255.255.0', '0.0.0.0')
    netif.create_ip6_linklocal_address()
    netif.add_ipv6_address('fd76:26ab:c037::2')
    netif.set_up()
    netif.set_link_up()
    logging.info('lwIP stack started')

    os_loop = asyncio.get_running_loop()
    lwip_stop_handler_fut = os_loop.create_future()


    def lwip_loop_runner():
        """
        This function runs the LwIP event loop. It is started in its dedicated thread.
        """
        logging.info('lwip loop thread starting')
        lwip_loop_factory = lambda: lwip.asyncio.LwipSelectorEventLoop(lwip_inst)
        try:
            with asyncio.Runner(loop_factory=lwip_loop_factory, debug=True) as runner:
                runner.run(lwip_loop_amain())
        finally:
            logging.info('lwip loop thread stopping')

    
    async def lwip_loop_amain():
        """
        This is the main coroutine for the LwIP event loop.
        """
        logging.info('lwip amain starting')
        lwip_loop = asyncio.get_running_loop()
        lwip_stop_event = asyncio.Event()
        lwip_stop_event.clear()

        def stop_trigger():
            logging.info('stop trigger starting')
            lwip_loop.call_soon_threadsafe(lwip_stop_event.set)
            logging.info('stop trigger stopping')

        os_loop.call_soon_threadsafe(lwip_stop_handler_fut.set_result, stop_trigger)

        # By default, LwIP sockets are dual-stack, so listening on :: will receive both IPv4 and IPv6
        # Note that asyncio.start_server deliberately turns off dual stack sockets
        # transport_v4, protocol_v4 = await lwip_loop.create_datagram_endpoint(
        #     DatagramEchoClientProtocol,
        #     local_addr=('0.0.0.0', 12345),
        # )
        transport_v6, protocol_v6 = await lwip_loop.create_datagram_endpoint(
            DatagramEchoClientProtocol,
            local_addr=('::', 12345),
        )

        async def echo_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            while True:
                data = await reader.read(4096)
                if not data:
                    break
                writer.write(data)
                await writer.drain()
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_server(echo_handler, ['0.0.0.0', '::'], 12345)

        try:
            while True:
                try:
                    async with asyncio.timeout(1):
                        await lwip_stop_event.wait()
                        break
                except TimeoutError:
                    logging.info('lwip loop heartbeat')
                    continue
        finally:
            server.close()
            # transport_v4.close()
            transport_v6.close()
            await server.wait_closed()
            # await protocol_v4.wait_closed()
            await protocol_v6.wait_closed()
            logging.info('lwip amain stopping')
    
    lwip_thread = threading.Thread(target=lwip_loop_runner)
    lwip_thread.start()

    logging.info('lwip loop thread created')
    
    lwip_stop_handler = await lwip_stop_handler_fut
    logging.info('lwip stop handler retrieved')

    try:
        while True:
            await asyncio.sleep(1)
            logging.info('os loop heartbeat')
    finally:
        lwip_stop_handler()
        logging.info('lwip stop handler called')
        await asyncio.to_thread(lwip_thread.join)
        logging.info('lwip loop thread joined')
        netif.set_link_down()
        netif.set_down()


if __name__ == '__main__':
    logging.basicConfig(level=logging.DEBUG)
    try:
        asyncio.run(amain())
    except (KeyboardInterrupt, SystemExit) as e:
        logging.info('Received %r', e)
