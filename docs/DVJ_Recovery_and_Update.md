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

When Klipper runs in a container with the host's /dev passed through, the
host must make both USB identities accessible, for example in
/etc/udev/rules.d/99-klipper-printer.rules:

    SUBSYSTEM=="tty", ATTRS{idVendor}=="1d50", ATTRS{idProduct}=="614e", MODE="0666"
    SUBSYSTEM=="tty", ATTRS{idVendor}=="03eb", ATTRS{idProduct}=="6124", MODE="0666"
