"""LPC1115 ROM ISP engine (DESIGN.md section 10).

Works on anything serial-like: `write(bytes)`, `read(size)` (b"" on timeout),
a settable `timeout`, and optionally `in_waiting`, `reset_input_buffer()`, `flush()`.
The algorithm and constants come from RRF's LpcIspUpdater.cpp.
"""

from __future__ import annotations

import binascii
import time
from typing import Callable, Optional

PART_ID_LPC1115 = 0x0005_0080
RAM_BUFFER = 0x1000_0300
BLOCK = 512
SECTOR = 4096
NUM_SECTORS = 16
UU_LINE_BYTES = 45
UNLOCK_CODE = 23130
CRYSTAL_KHZ = 12000
SYNC_TIMEOUT = 1.0
CMD_TIMEOUT = 5.0
MAX_ATTEMPTS = 3
SYNC_TRIES = 3
POLL = 0.05

ROM_ERRORS = {
    1: "INVALID_COMMAND",
    2: "SRC_ADDR_ERROR",
    3: "DST_ADDR_ERROR",
    4: "SRC_ADDR_NOT_MAPPED",
    5: "DST_ADDR_NOT_MAPPED",
    6: "COUNT_ERROR",
    7: "INVALID_SECTOR",
    8: "SECTOR_NOT_BLANK",
    9: "SECTOR_NOT_PREPARED_FOR_WRITE_OPERATION",
    10: "COMPARE_ERROR",
    11: "BUSY",
    12: "PARAM_ERROR",
    13: "ADDR_ERROR",
    14: "ADDR_NOT_MAPPED",
    15: "CMD_LOCKED",
    16: "INVALID_CODE",
    17: "INVALID_BAUD_RATE",
    18: "INVALID_STOP_BIT",
    19: "CODE_READ_PROTECTION_ENABLED",
}


class IspError(Exception):
    """The ISP conversation failed."""


class IspTimeout(IspError):
    pass


class IspCommandError(IspError):
    def __init__(self, command: str, code: int):
        self.command = command
        self.code = code
        super().__init__(
            f"ROM rejected '{command}': {code} {ROM_ERRORS.get(code, 'unknown error')}"
        )


class PartIdMismatch(IspError):
    def __init__(self, got: int, expected: int):
        self.got = got
        self.expected = expected
        super().__init__(
            f"part ID {got:#010x}, expected {expected:#010x}: wrong chip or wiring"
        )


def block_order(padded_length: int) -> list[int]:
    """Block 0 (vectors) last, so an interrupted flash leaves the ROM in ISP."""
    order = list(range(SECTOR, padded_length, BLOCK))
    order += range(BLOCK, min(padded_length, SECTOR), BLOCK)
    order.append(0)
    return order


def uuencode(block: bytes) -> list[bytes]:
    """LPC-style uuencoded lines (45 bytes each, '`' for zero), CRLF-terminated."""
    return [
        binascii.b2a_uu(block[i : i + UU_LINE_BYTES], backtick=True)[:-1] + b"\r\n"
        for i in range(0, len(block), UU_LINE_BYTES)
    ]


class LpcIsp:
    def __init__(
        self,
        ser,
        *,
        sync_timeout: float = SYNC_TIMEOUT,
        cmd_timeout: float = CMD_TIMEOUT,
        sync_tries: int = SYNC_TRIES,
        log: Optional[Callable[[str], None]] = None,
    ):
        self.ser = ser
        self.sync_timeout = sync_timeout
        self.cmd_timeout = cmd_timeout
        self.sync_tries = sync_tries
        self.log = log or (lambda _msg: None)
        self._buf = bytearray()
        ser.timeout = POLL

    # -- wire ---------------------------------------------------------------

    def _send(self, data) -> None:
        if isinstance(data, str):
            data = data.encode("ascii")
        self.ser.write(data)
        flush = getattr(self.ser, "flush", None)
        if flush:
            flush()

    def _drain(self) -> None:
        self._buf.clear()
        reset = getattr(self.ser, "reset_input_buffer", None)
        if reset:
            reset()

    def _read_line(self, timeout: float) -> str:
        deadline = time.monotonic() + timeout
        while True:
            i = self._buf.find(b"\n")
            if i >= 0:
                line = bytes(self._buf[:i]).replace(b"\r", b"")
                del self._buf[: i + 1]
                if line:
                    return line.decode("ascii", "replace")
                continue
            if time.monotonic() >= deadline:
                raise IspTimeout("timed out waiting for the LPC")
            n = max(1, getattr(self.ser, "in_waiting", 0) or 0)
            self._buf += self.ser.read(n)

    def _wait_line(self, expected: str, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while True:
            line = self._read_line(max(0.0, deadline - time.monotonic())).lstrip("?")
            if line == expected:
                return

    def _read_code(self, timeout: float) -> int:
        """Next numeric line: the ROM's return code (echoed text is skipped)."""
        deadline = time.monotonic() + timeout
        while True:
            line = self._read_line(max(0.0, deadline - time.monotonic()))
            if line.isdigit():
                return int(line)

    def command(self, text: str, *, timeout: Optional[float] = None) -> None:
        """Send one command line and require return code 0."""
        self._send(text + "\r\n")
        code = self._read_code(self.cmd_timeout if timeout is None else timeout)
        if code != 0:
            raise IspCommandError(text, code)

    def _read_number(self) -> int:
        line = self._read_line(self.cmd_timeout)
        if not line.isdigit():
            raise IspError(f"expected a number from the ROM, got {line!r}")
        return int(line)

    # -- protocol -----------------------------------------------------------

    def sync(self) -> None:
        for attempt in range(1, self.sync_tries + 1):
            self._drain()
            self._send("?")
            try:
                self._wait_line("Synchronized", self.sync_timeout)
                break
            except IspTimeout:
                if attempt == self.sync_tries:
                    raise IspTimeout(
                        f"no 'Synchronized' from the LPC after {self.sync_tries} tries"
                    ) from None
        self._send("Synchronized\r\n")
        self._wait_line("OK", self.sync_timeout)
        self._send(f"{CRYSTAL_KHZ}\r\n")
        self._wait_line("OK", self.sync_timeout)
        # Echo off, so later replies are unambiguous.
        self._send("A 0\r\n")
        if self._read_code(self.sync_timeout) != 0:
            raise IspError("ROM refused 'A 0'")

    def unlock(self) -> None:
        self.command(f"U {UNLOCK_CODE}")

    def read_part_id(self) -> int:
        self.command("J")
        return self._read_number()

    def check_part_id(self, expected: int = PART_ID_LPC1115) -> int:
        got = self.read_part_id()
        if got != expected:
            raise PartIdMismatch(got, expected)
        return got

    def read_boot_version(self) -> str:
        self.command("K")
        major = self._read_number()
        try:
            minor = self._read_number()
        except IspTimeout:
            return str(major)
        return f"{major}.{minor}"

    def prepare(self, first: int, last: int) -> None:
        self.command(f"P {first} {last}")

    def erase(self, first: int, last: int) -> None:
        self.command(f"E {first} {last}")

    def _send_block_data(self, block: bytes) -> None:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            self._send(b"".join(uuencode(block)))
            self._send(f"{sum(block) & 0xFFFF_FFFF}\r\n")
            reply = self._read_line(self.cmd_timeout)
            if reply == "OK":
                return
            if reply != "RESEND":
                raise IspError(f"unexpected reply to block data: {reply!r}")
            self.log(f"RESEND (attempt {attempt}/{MAX_ATTEMPTS})")
        raise IspError(f"ROM asked for RESEND {MAX_ATTEMPTS} times, giving up")

    def write_block(self, offset: int, data: bytes, *, verify: bool = True) -> None:
        block = data.ljust(BLOCK, b"\xff")
        sector = offset // SECTOR
        self.command(f"W {RAM_BUFFER} {BLOCK}")
        self._send_block_data(block)
        self.command(f"P {sector} {sector}")
        self.command(f"C {offset} {RAM_BUFFER} {BLOCK}")
        # The ROM maps its own vectors over flash 0..511 while ISP is active,
        # so block 0 cannot be compared.
        if verify and offset != 0:
            self.command(f"M {offset} {RAM_BUFFER} {BLOCK}")

    def flash(
        self,
        image: bytes,
        *,
        verify: bool = True,
        progress: Optional[Callable[[int, int], None]] = None,
    ) -> None:
        """Sync, check the part, erase everything, write block 0 last."""
        padded = -(-len(image) // BLOCK) * BLOCK
        self.sync()
        self.unlock()
        self.check_part_id()  # a wrong chip stops here, before anything is erased
        self.prepare(0, NUM_SECTORS - 1)
        self.erase(0, NUM_SECTORS - 1)
        order = block_order(padded)
        for done, offset in enumerate(order, 1):
            self.write_block(offset, image[offset : offset + BLOCK], verify=verify)
            if progress:
                progress(done, len(order))
