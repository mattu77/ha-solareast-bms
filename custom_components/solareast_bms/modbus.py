"""Minimal async Modbus TCP reader for the SolarEast BMS Wi-Fi module.

The module (an ESP32) only tolerates about one request every 30 seconds and
wants a fresh TCP connection for each one, so this client opens a connection
per request and enforces a minimum gap between requests.
"""
from __future__ import annotations

import asyncio
import random
import struct

FC_HOLDING = 3
FC_INPUT = 4


class ModbusError(Exception):
    """Raised when a request fails."""


class ModbusNoAnswer(ModbusError):
    """The TCP connection was accepted but no reply came.

    This is what the BMS does when it is asked too soon after the previous
    request, so it is worth one retry after a pause.
    """


async def read_registers(
    host: str,
    port: int,
    unit: int,
    function: int,
    address: int,
    count: int,
    timeout: float = 8.0,
) -> list[int]:
    """Open a connection, read `count` registers and close it again."""
    writer = None
    connected = False
    # A random transaction id per request. When two clients talk to the BMS at
    # the same time its Wi-Fi module can deliver an answer to the wrong one;
    # the id is how such a stray answer is recognised and thrown away.
    tid = random.randrange(1, 0x10000)
    try:
        async with asyncio.timeout(timeout):
            reader, writer = await asyncio.open_connection(host, port)
            connected = True
            writer.write(struct.pack(">HHHBBHH", tid, 0, 6, unit, function, address, count))
            await writer.drain()
            header = await reader.readexactly(7)
            length = struct.unpack(">H", header[4:6])[0]
            if not 2 <= length <= 260:
                raise ModbusError("Malformed Modbus header")
            body = await reader.readexactly(length - 1)
    except ModbusError:
        raise
    except (OSError, asyncio.IncompleteReadError, TimeoutError) as err:
        cls = ModbusNoAnswer if connected else ModbusError
        raise cls(f"{type(err).__name__}: {err}") from err
    finally:
        if writer is not None:
            writer.close()
            try:
                async with asyncio.timeout(2):
                    await writer.wait_closed()
            except (OSError, TimeoutError):
                pass
    if struct.unpack(">H", header[0:2])[0] != tid or header[6] != unit:
        raise ModbusError("Answer belongs to another request (is a second Modbus client polling the BMS?)")
    if not body or body[0] != function:
        code = body[1] if len(body) > 1 else None
        raise ModbusError(f"Modbus exception {code}")
    nbytes = body[1]
    if nbytes != count * 2 or len(body) < 2 + nbytes:
        raise ModbusError("Short Modbus response")
    return list(struct.unpack(f">{count}H", body[2 : 2 + nbytes]))


class SolarEastClient:
    """Rate-limited reader bound to one BMS."""

    def __init__(self, host: str, port: int, unit: int, min_interval: float) -> None:
        self.host = host
        self.port = port
        self.unit = unit
        self.min_interval = min_interval
        self._lock = asyncio.Lock()
        self._last = 0.0

    async def read(self, function: int, address: int, count: int) -> list[int]:
        """Read registers, waiting if the previous request was too recent."""
        async with self._lock:
            loop = asyncio.get_running_loop()
            wait = self._last + self.min_interval - loop.time()
            if self._last and wait > 0:
                await asyncio.sleep(wait)
            try:
                return await read_registers(
                    self.host, self.port, self.unit, function, address, count
                )
            finally:
                self._last = loop.time()
