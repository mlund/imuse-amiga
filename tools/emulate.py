"""Run a game's own code, to have its notes to compare with.

    machine = Machine(image)               # laid out from address 0
    machine.call(START, d0=1)
    for machine.now in range(1, 500):
        machine.call(TICK)
    machine.writes                         # (time, register, value) for the sound chip

Library calls need an answer: answer(address, function) runs the function instead.
Needs unicorn: uv run --with unicorn python CHECK.py
"""

import struct
from collections.abc import Callable

from unicorn import (
    UC_ARCH_M68K,
    UC_HOOK_CODE,
    UC_HOOK_MEM_WRITE,
    UC_MODE_BIG_ENDIAN,
    Uc,
)
from unicorn.m68k_const import (
    UC_CPU_M68K_M68000,
    UC_M68K_REG_A0,
    UC_M68K_REG_A7,
    UC_M68K_REG_D0,
    UC_M68K_REG_PC,
    UC_M68K_REG_SR,
)

MEMORY, CHIPS = 0x200000, 0xDFF000
STACK, RETURN = 0x1F0000, 0x1FF000
RTS = b"\x4e\x75"
SUPERVISOR = 0x2700


class Machine:
    def __init__(self, image: bytes, base: int = 0) -> None:
        self.uc = Uc(UC_ARCH_M68K, UC_MODE_BIG_ENDIAN)
        self.uc.ctl_set_cpu_model(UC_CPU_M68K_M68000)
        self.uc.mem_map(0, MEMORY)
        self.uc.mem_map(0xBF0000, 0x10000)
        self.uc.mem_map(0xDF0000, 0x10000)
        self.uc.mem_write(base, bytes(image))
        self.now = 0
        self.writes: list[tuple[int, int, int]] = []
        self.uc.hook_add(
            UC_HOOK_MEM_WRITE, self._record, begin=CHIPS, end=CHIPS + 0xFFF
        )

    def _record(
        self, _uc: Uc, _access: int, at: int, size: int, value: int, _data: object
    ) -> None:
        register = at - CHIPS
        if size == 4:
            self.writes.append((self.now, register, value >> 16 & 0xFFFF))
            register += 2
        self.writes.append((self.now, register, value & 0xFFFF))

    def call(self, address: int, *stack: int, limit: int = 5_000_000, **registers: int):
        """Call a subroutine. What is for the stack is pushed as longs, as C does."""
        # The mode first: changing it swaps the stack pointer
        self.uc.reg_write(UC_M68K_REG_SR, SUPERVISOR)
        self.uc.reg_write(UC_M68K_REG_A7, STACK)
        self.write(STACK, RETURN, *stack)
        for name, value in registers.items():
            self.uc.reg_write(_register(name), value & 0xFFFFFFFF)
        self.uc.emu_start(address, RETURN, count=limit)
        if (at := self.uc.reg_read(UC_M68K_REG_PC)) != RETURN:
            raise RuntimeError(f"{address:#x} did not return; now at {at:#x}")

    def answer(self, address: int, function: Callable[["Machine"], None]) -> None:
        self.uc.mem_write(address, RTS)
        self.uc.hook_add(
            UC_HOOK_CODE, lambda *_: function(self), begin=address, end=address
        )

    def __getitem__(self, name: str) -> int:
        return self.uc.reg_read(_register(name))

    def __setitem__(self, name: str, value: int) -> None:
        self.uc.reg_write(_register(name), value & 0xFFFFFFFF)

    def read(self, at: int, kind: str = "I") -> int:
        """Read a number: B, H or I, or a small letter if it has a sign."""
        size = struct.calcsize(f">{kind}")
        return struct.unpack(f">{kind}", self.uc.mem_read(at, size))[0]

    def write(self, at: int, *longs: int) -> None:
        self.uc.mem_write(at, struct.pack(f">{len(longs)}I", *longs))


def _register(name: str) -> int:
    return {"d": UC_M68K_REG_D0, "a": UC_M68K_REG_A0}[name[0]] + int(name[1])
