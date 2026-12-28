# DL16 driver

From [MichaelMIL/alientek-dl16](https://github.com/MichaelMIL/alientek-dl16),
commit `292ba79b78e64368c6693e430734d7ea3b1db55a`, MIT licence (see [LICENSE](LICENSE)).

Changed here:

- `protocol.py`: limits of the standard DL16 (250 MHz, 1 Gbit) in place of the
  DL16 Plus, and at most 0.5 GB of raw data in one capture.
- `driver.py`: without starting the vendor's app and without PWM start. Roll mode ends
  with an error when no data comes for 3 s, and goes on when a signal interrupts libusb.
- `analysis.py`: only the signals and the UART, SPI and I2C decoders.
- Imports are relative.
