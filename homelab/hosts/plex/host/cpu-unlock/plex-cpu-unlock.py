#!/usr/bin/env python3
"""plex-cpu-unlock: lift the BIOS "low power" CPU lock on plex at boot.

Why this exists (measured 2026-12-05, see the plex runbook):
plex is a Dell OptiPlex 7050 Micro. At every power-on its BIOS (1.5.2 and 1.27.0 alike)
programs MSR 0x194 FLEX_RATIO to the minimum ratio (8 = 800 MHz), LOCKS it, and sets the
turbo-disable bit. That is Dell's reduced-performance mode, most likely because it cannot
identify the power adapter. The lock cannot be undone from the OS, but the turbo-disable
bit can: with Turbo back on, the chip runs its normal range (3.3 to 3.65 GHz measured)
inside its normal power limit (35 W sustained).

What it does, in this order:
  1. If the BIOS is NOT throttling (flex ratio above the minimum, or Turbo already allowed),
     it changes nothing. So after a real fix (new adapter, repaired socket) it is a no-op.
  2. Caps the short burst power limit (PL2) to PLEX_PL2_CAP_W watts (default 45), so the
     whole box stays well inside a 65 W adapter. It only ever lowers the limit.
  3. Clears bit 38 of IA32_MISC_ENABLE (MSR 0x1A0) on every logical CPU.
  4. Tells intel_pstate that Turbo is allowed and checks the result.

Everything here is lost at reboot, which is why plex-cpu-unlock.service runs it at boot.
Installed by .github/workflows/plex-deploy.yml. Never edit the installed copy.
"""
import glob
import os
import struct
import subprocess
import sys

MSR_PLATFORM_INFO = 0xCE
MSR_FLEX_RATIO = 0x194
MSR_MISC_ENABLE = 0x1A0
TURBO_DISABLE_BIT = 38
PL2_FILE = "/sys/class/powercap/intel-rapl:0/constraint_1_power_limit_uw"
NO_TURBO = "/sys/devices/system/cpu/intel_pstate/no_turbo"
MAX_FREQ = "/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq"


def rdmsr(cpu, msr):
    fd = os.open("/dev/cpu/%d/msr" % cpu, os.O_RDONLY)
    try:
        return struct.unpack("<Q", os.pread(fd, 8, msr))[0]
    finally:
        os.close(fd)


def wrmsr(cpu, msr, value):
    fd = os.open("/dev/cpu/%d/msr" % cpu, os.O_WRONLY)
    try:
        os.pwrite(fd, struct.pack("<Q", value), msr)
    finally:
        os.close(fd)


def main():
    pl2_cap_w = int(os.environ.get("PLEX_PL2_CAP_W", "45"))
    if not 25 <= pl2_cap_w <= 55:
        print("PLEX_PL2_CAP_W must be between 25 and 55, got %d" % pl2_cap_w)
        return 1

    subprocess.run(["modprobe", "msr"], check=True)
    cpus = sorted(int(p.split("/")[3]) for p in glob.glob("/dev/cpu/[0-9]*/msr"))
    if not cpus:
        print("no /dev/cpu/*/msr devices; cannot read the CPU state")
        return 1

    flex = rdmsr(0, MSR_FLEX_RATIO)
    flex_ratio, flex_on, flex_locked = (flex >> 8) & 0xFF, (flex >> 16) & 1, (flex >> 20) & 1
    min_ratio = (rdmsr(0, MSR_PLATFORM_INFO) >> 40) & 0xFF
    turbo_off = [(rdmsr(c, MSR_MISC_ENABLE) >> TURBO_DISABLE_BIT) & 1 for c in cpus]
    print("BIOS state: flex ratio %d (enabled=%d locked=%d), minimum ratio %d, "
          "turbo-disable set on %d of %d CPUs"
          % (flex_ratio, flex_on, flex_locked, min_ratio, sum(turbo_off), len(cpus)))

    if not (flex_on and flex_ratio <= min_ratio and any(turbo_off)):
        print("The BIOS is not holding the CPU at its minimum, or Turbo is already allowed. "
              "Nothing to do.")
        return 0

    # 1. burst power cap first, and only ever downwards
    want_uw = pl2_cap_w * 1000000
    with open(PL2_FILE) as f:
        cur_uw = int(f.read())
    if cur_uw > want_uw:
        with open(PL2_FILE, "w") as f:
            f.write(str(want_uw))
        print("burst power limit (PL2) lowered from %d W to %d W" % (cur_uw // 1000000, pl2_cap_w))
    else:
        print("burst power limit (PL2) already %d W, left alone" % (cur_uw // 1000000))

    # 2. allow Turbo again on every logical CPU
    for c in cpus:
        v = rdmsr(c, MSR_MISC_ENABLE)
        if (v >> TURBO_DISABLE_BIT) & 1:
            wrmsr(c, MSR_MISC_ENABLE, v & ~(1 << TURBO_DISABLE_BIT))
    still = sum((rdmsr(c, MSR_MISC_ENABLE) >> TURBO_DISABLE_BIT) & 1 for c in cpus)
    if still:
        print("turbo-disable bit could not be cleared on %d CPUs" % still)
        return 1

    # 3. tell the frequency driver
    with open(NO_TURBO, "w") as f:
        f.write("0")
    with open(MAX_FREQ) as f:
        max_khz = int(f.read())
    if max_khz <= 1000000:
        print("driver still reports a maximum of %d MHz; unlock did not take effect" % (max_khz // 1000))
        return 1
    print("unlocked: maximum frequency is now %d MHz" % (max_khz // 1000))
    return 0


if __name__ == "__main__":
    sys.exit(main())
