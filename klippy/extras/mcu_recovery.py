# Pause instead of shutting down when a secondary mcu restarts or hangs
#
# This file may be distributed under the terms of the GNU GPLv3 license.
#
# Only use this for an mcu without steppers or endstops.  Its heaters are
# switched off and the print is paused; the mcu is then reset through
# reset_pin (an [output_pin] of another mcu, low = reset) and configured
# again.  If that fails, the printer shuts down as it normally would.
import logging

RESET_TIME = 0.100
BOOT_TIME = 0.500
CHECK_TIME = 1.000

class MCURecovery:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.name = config.get_name().split()[-1]
        self.reset_pin_name = 'output_pin ' + config.get('reset_pin')
        self.max_faults = config.getint('max_faults', 3, minval=1)
        self.fault_window = config.getfloat('fault_window', 3600., above=0.)
        self.faults = []
        self.fault_count = 0
        self.recovering = False
        self.reset_pin = self.mcu = None
        # Serializes the periodic check with a recovery
        self.lock = self.reactor.mutex()
        self.heaters = self.printer.load_object(config, 'heaters')
        self.printer.register_event_handler("klippy:ready", self._handle_ready)
    def _handle_ready(self):
        self.mcu = self.printer.lookup_object('mcu ' + self.name)
        self.reset_pin = self.printer.lookup_object(self.reset_pin_name)
        self.mcu.set_recovery(self)
        self.reactor.register_timer(self._check_config,
                                    self.reactor.monotonic() + CHECK_TIME)
    def _check_config(self, eventtime):
        # A quick reboot can go unnoticed, as the link may resynchronize on
        # its own, so ask the mcu whether it still has its configuration
        if self.printer.is_shutdown():
            return self.reactor.NEVER
        if not self.recovering:
            with self.lock:
                try:
                    if not self.mcu.is_configured():
                        self._fault("restarted")
                except Exception:
                    # No response; the timeout check handles that
                    logging.info("MCU '%s' did not answer the config check",
                                 self.name)
        return self.reactor.monotonic() + CHECK_TIME
    def get_status(self, eventtime):
        return {'recovering': self.recovering,
                'fault_count': self.fault_count}
    # Fault notifications from mcu.py; return True if the fault is handled
    def note_restart(self):
        # Called from the serial background thread
        if self.printer.is_shutdown():
            return False
        self.reactor.register_async_callback(
            (lambda et: self._fault("restarted")))
        return True
    def note_timeout(self):
        if self.printer.is_shutdown():
            return False
        self._fault("stopped responding")
        return True
    def _fault(self, reason):
        if self.recovering or self.printer.is_shutdown():
            return
        now = self.reactor.monotonic()
        self.faults = [t for t in self.faults if now - t < self.fault_window]
        self.faults.append(now)
        self.fault_count += 1
        if len(self.faults) > self.max_faults:
            self.printer.invoke_shutdown(
                "MCU '%s' %s too often" % (self.name, reason))
            return
        self.recovering = True
        msg = "MCU '%s' %s; heaters off, print paused" % (self.name, reason)
        logging.warning(msg)
        self.heaters.turn_off_all_heaters()
        print_stats = self.printer.lookup_object('print_stats', None)
        pause = self.printer.lookup_object('pause_resume', None)
        printing = (print_stats is not None and pause is not None
                    and print_stats.get_status(now)['state'] == 'printing')
        if printing:
            # Stop reading the file now; park once the gcode lock is free
            pause.send_pause_command()
        self.reactor.register_callback(
            (lambda et: self._recover(msg, printing)))
    def _set_reset_pin(self, value, delay):
        mcu_pin = self.reset_pin.mcu_pin
        curtime = self.reactor.monotonic()
        print_time = mcu_pin.get_mcu().estimated_print_time(curtime) + 0.200
        self.reset_pin.gcrq.send_async_request(value, print_time + delay)
    def _recover(self, msg, printing):
        gcode = self.printer.lookup_object('gcode')
        try:
            gcode.respond_raw("!! " + msg)
            self._set_reset_pin(0., 0.)
            self._set_reset_pin(1., RESET_TIME)
            self.reactor.pause(self.reactor.monotonic()
                               + 0.200 + RESET_TIME + BOOT_TIME)
            # A config check may be waiting for a reply that will never
            # come while it holds the lock; dropping the session releases it
            self.mcu.reset_session()
            with self.lock:
                self.mcu.recover()
        except Exception as e:
            logging.exception("MCU '%s' recovery failed", self.name)
            self.printer.invoke_shutdown(
                "MCU '%s' recovery failed: %s" % (self.name, e))
            return
        self.recovering = False
        gcode.respond_info("MCU '%s' recovered. Check temperatures, reheat,"
                           " then resume." % (self.name,))
        if printing:
            gcode.run_script("PAUSE")

def load_config_prefix(config):
    return MCURecovery(config)
