#!/usr/bin/env python3
# Build and flash both Da Vinci Jr 1.0 micro-controllers from the host
#
# This file may be distributed under the terms of the GNU GPLv3 license.
#
# Usage: update.py [--only sam|lpc] [--no-build]
#
# The SAM4E8E enters its ROM boot loader in software (no erase jumper).
# The LPC1115 is flashed through the SAM's UART1 bridge, with its reset
# and ISP pins driven by the SAM while Klipper is stopped.
import argparse, glob, json, os, socket, subprocess, sys, time
import serial

KLIPPER = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
sys.path.insert(0, os.path.join(KLIPPER, 'klippy'))
sys.path.insert(0, os.path.join(KLIPPER, 'scripts'))
import reactor, serialhdl
from flash_usb import enter_bootloader
from image import validate
from lpc_isp import LpcIsp

# A container is given only the printer's USB port, as fixed device nodes
# that carry both the Klipper firmware and the ROM boot loader
NODES = {'if00': '/dev/klipper/main', 'if02': '/dev/klipper/lpc'}
TARGETS = {'sam': 'sam4e8e-uart-bridge', 'lpc': 'lpc1115'}
API_SOCKET = os.path.expanduser('~/printer_data/comms/klippy.sock')
PC15_RESET, PC13_ISP = 0, 1
BOSSAC = 'lib/bossac/bin/bossac'
# SAM4E reset controller: reset the core and peripherals.  "bossac -R" also
# asserts the external reset line, and it has left this board hung
RSTC_CR, RSTC_RESET = 0x400E1800, 0xA5000005

def usb_id(port):
    try:
        dev = os.stat(port).st_rdev
        usbdev = os.path.realpath('/sys/dev/char/%d:%d/device/..'
                                  % (os.major(dev), os.minor(dev)))
        with open(usbdev + '/idVendor') as vendor:
            with open(usbdev + '/idProduct') as product:
                return vendor.read().strip() + ':' + product.read().strip()
    except OSError:
        return None

def find_port(interface):
    if usb_id(NODES[interface]) == '1d50:614e':
        return NODES[interface]
    ports = glob.glob('/dev/serial/by-id/usb-Klipper_sam4e8e_*-%s'
                      % (interface,))
    return ports[0] if len(ports) == 1 else None

def run(*args):
    print('+ ' + ' '.join(args), flush=True)
    subprocess.check_call(args, cwd=KLIPPER)

def make(target, *goals):
    out = 'out/dvj-%s/' % (target,)
    config = out + '.config'
    os.makedirs(os.path.join(KLIPPER, out), exist_ok=True)
    return ['make', 'OUT=' + out, 'KCONFIG_CONFIG=' + config] + list(goals)

def build(target):
    cmd = make(target)
    with open(os.path.join(KLIPPER, 'test/configs',
                           TARGETS[target] + '.config')) as f:
        config = f.read()
    # "clean" removes the output directory, including the config in it
    run(*(cmd + ['clean']))
    os.makedirs(os.path.join(KLIPPER, cmd[1].split('=')[1]), exist_ok=True)
    with open(os.path.join(KLIPPER, cmd[2].split('=')[1]), 'w') as f:
        f.write(config)
    run(*(cmd + ['olddefconfig']))
    run(*(cmd + ['-j4']))

def check_not_printing():
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(5)
        s.connect(API_SOCKET)
    except OSError:
        return
    req = {'id': 1, 'method': 'objects/query',
           'params': {'objects': {'print_stats': ['state']}}}
    s.sendall(json.dumps(req).encode() + b'\x03')
    data = b''
    while b'\x03' not in data:
        data += s.recv(4096)
    status = json.loads(data.split(b'\x03')[0]).get('result', {})
    state = status.get('status', {}).get('print_stats', {}).get('state')
    if state in ('printing', 'paused'):
        sys.exit('refusing to flash: a print is %s' % (state,))

def find_sam_loader():
    if usb_id(NODES['if00']) == '03eb:6124':
        return NODES['if00']
    ports = glob.glob('/dev/serial/by-id/usb-*03eb_6124*')
    return os.path.realpath(ports[0]) if len(ports) == 1 else None

def wait_for(found, what, timeout=20.):
    for i in range(int(timeout / .2)):
        res = found()
        if res:
            time.sleep(1.)
            return res
        time.sleep(.2)
    sys.exit('%s did not appear' % (what,))

def reset_sam(port):
    # Write the reset register with the ROM boot loader's binary protocol
    with serial.Serial(port, 115200, timeout=1.) as ser:
        ser.write(b'N#')
        ser.read(2)
        ser.write(b'W%08X,%08X#' % (RSTC_CR, RSTC_RESET))
        ser.flush()

def flash_sam():
    # A SAM left in its ROM boot loader by an earlier failure is used as is
    if not find_sam_loader():
        port = find_port('if00')
        if port is None:
            sys.exit('neither Klipper nor the SAM boot loader was found')
        enter_bootloader(port)
    port = wait_for(find_sam_loader, 'SAM boot loader')
    if not os.access(port, os.R_OK | os.W_OK):
        sys.exit('no permission for the SAM boot loader at %s.  Give it read'
                 ' and write access, then rerun this script' % (port,))
    if not os.path.exists(os.path.join(KLIPPER, BOSSAC)):
        run('make', '-C', 'lib/bossac', 'bin/bossac')
    run(BOSSAC, '-U', '-p', port, '-e', '-w', 'out/dvj-sam/klipper.bin', '-v')
    # Set the boot-from-flash bit, then boot the new firmware
    run(BOSSAC, '-U', '-p', port, '-b')
    reset_sam(port)
    def running():
        return find_port('if00') and find_port('if02')
    for i in range(150):
        if running():
            break
        time.sleep(.2)
    else:
        print('\n*** The SAM did not come back.  Power cycle the printer'
              ' (off 10 s, then on) ***\n', flush=True)
    wait_for(running, 'The flashed SAM (power cycle the printer)',
             timeout=600.)

class SamPins:
    # Drive the LPC reset and ISP pins through the SAM's Klipper firmware
    def __init__(self, eventreactor):
        self.reactor = eventreactor
        self.ser = self._connect()
        if self.ser.send_with_response('get_config', 'config')['is_config']:
            self.ser.send('reset')
            self.reactor.pause(self.reactor.monotonic() + .1)
            self.ser.disconnect()
            self.reactor.pause(self.reactor.monotonic() + 3.)
            self.ser = self._connect()
        self.ser.send('allocate_oids count=2')
        for oid, pin in ((PC15_RESET, 'PC15'), (PC13_ISP, 'PC13')):
            self.ser.send('config_digital_out oid=%d pin=%s value=1'
                          ' default_value=1 max_duration=0' % (oid, pin))
        self.ser.send('finalize_config crc=0')
    def _connect(self):
        # After a reset the SAM can take several seconds to reappear
        port = wait_for(lambda: find_port('if00'), 'SAM')
        ser = serialhdl.SerialReader(self.reactor)
        ser.connect_uart(port, 250000)
        return ser
    def set(self, oid, value, delay):
        self.ser.send('update_digital_out oid=%d value=%d' % (oid, value))
        self.reactor.pause(self.reactor.monotonic() + delay)
    def boot_lpc(self, isp):
        self.set(PC13_ISP, 0 if isp else 1, .01)
        self.set(PC15_RESET, 0, .05)
        self.set(PC15_RESET, 1, .1)
        self.set(PC13_ISP, 1, .01)
    def close(self):
        # Leave the SAM unconfigured for Klipper
        self.ser.send('reset')
        self.reactor.pause(self.reactor.monotonic() + .1)
        self.ser.disconnect()

def flash_lpc():
    with open(os.path.join(KLIPPER, 'out/dvj-lpc/klipper.bin'), 'rb') as f:
        image = validate(f.read())
    error = []
    def flash(eventtime):
        pins = None
        try:
            pins = SamPins(eventreactor)
            with serial.Serial(find_port('if02'), 115200, timeout=.05) as ser:
                try:
                    pins.boot_lpc(isp=True)
                    def progress(done, total):
                        if done == total or not done % 2:
                            print('  %d/%d blocks' % (done, total))
                    LpcIsp(ser, log=print).flash(image, verify=True,
                                                 progress=progress)
                finally:
                    pins.boot_lpc(isp=False)
        except Exception as e:
            error.append(e)
        finally:
            if pins is not None:
                pins.close()
            eventreactor.end()
    eventreactor = reactor.Reactor()
    eventreactor.register_callback(flash)
    eventreactor.run()
    eventreactor.finalize()
    if error:
        sys.exit('LPC flash failed (rerun to retry): %s' % (error[0],))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--only', choices=sorted(TARGETS))
    parser.add_argument('--no-build', action='store_true')
    args = parser.parse_args()
    targets = [args.only] if args.only else ['sam', 'lpc']
    check_not_printing()
    if not args.no_build:
        for target in targets:
            build(target)
    run('systemctl', 'stop', 'klipper')
    try:
        # The LPC goes first, as flashing the SAM may need a power cycle.  A
        # SAM stuck in its boot loader can't reach the LPC, so it goes first.
        order = ['sam', 'lpc'] if find_sam_loader() else ['lpc', 'sam']
        for target in order:
            if target in targets:
                {'sam': flash_sam, 'lpc': flash_lpc}[target]()
    finally:
        run('systemctl', 'start', 'klipper')
    print('done')

if __name__ == '__main__':
    main()
