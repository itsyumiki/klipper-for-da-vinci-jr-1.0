# Da Vinci Jr 1.0: LPC1115 fault recovery and firmware updates

## LPC1115 recovery

    [output_pin lpc_reset]
    pin: PC15
    value: 1
    shutdown_value: 1

    [mcu_recovery lpc1115]
    reset_pin: lpc_reset
    #max_faults: 3        # more than this within fault_window shuts down
    #fault_window: 3600

If the LPC1115 restarts or stops responding, Klipper turns off all heaters,
pauses the print, resets and reconfigures the LPC and waits. Check the
temperatures, reheat, then RESUME. Faults reported by the LPC firmware
itself (for example "ADC out of range") still shut the printer down.

Only use this for a micro-controller without steppers or endstops. The
heater output must be off while the LPC is held in reset.

## Updating both micro-controllers

    ~/klippy-env/bin/python ~/klipper/scripts/dvj/update.py

The script resets the SAM after flashing it, so no one needs to be at the
printer. If the SAM does not come back within 30 seconds, it asks for a power
cycle and waits up to 10 minutes for it.

Builds both firmwares, stops Klipper, flashes the LPC1115 through the SAM and
then the SAM4E8E (software boot loader entry, no erase jumper), and starts
Klipper again. Use `--only sam` or `--only lpc` for one of them.
Run it as root (it uses systemctl) with a Python that has pyserial;
`lib/bossac` is built if missing.

## Running Klipper in a container

Give the container only the printer's USB port.  A udev rule on the host
creates device nodes for that port, and the container gets that directory
as `/dev/klipper`.  The same node serves Klipper and the SAM boot loader.
Replace `1-3.3` with the port in use (see `dmesg`); the printer has to stay
on it.  In /etc/udev/rules.d/99-klipper-printer.rules:

    SUBSYSTEM=="mem", KERNEL=="null", ACTION=="add", RUN+="/bin/mkdir -p /dev/klipper"
    SUBSYSTEM=="tty", KERNELS=="1-3.3:1.0", ACTION=="add", RUN+="/bin/sh -c 'mkdir -p /dev/klipper; rm -f /dev/klipper/main; mknod -m 0666 /dev/klipper/main c %M %m'"
    SUBSYSTEM=="tty", KERNELS=="1-3.3:1.2", ACTION=="add", RUN+="/bin/sh -c 'mkdir -p /dev/klipper; rm -f /dev/klipper/lpc; mknod -m 0666 /dev/klipper/lpc c %M %m'"
    SUBSYSTEM=="tty", KERNELS=="1-3.3:1.0", ACTION=="remove", RUN+="/bin/rm -f /dev/klipper/main"
    SUBSYSTEM=="tty", KERNELS=="1-3.3:1.2", ACTION=="remove", RUN+="/bin/rm -f /dev/klipper/lpc"

With incus (other container managers also need to allow character major 166):

    incus config set <name> raw.lxc "lxc.cgroup2.devices.allow = c 166:* rwm"
    incus config device add <name> klipper-ports disk source=/dev/klipper path=/dev/klipper

Then use `serial: /dev/klipper/main` for `[mcu]` and `serial: /dev/klipper/lpc`
for `[mcu lpc1115]`.
