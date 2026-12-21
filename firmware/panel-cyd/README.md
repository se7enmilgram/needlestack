# Panel firmware: ESP32-2432S028R ("Cheap Yellow Display")

Firmware for the [panel](../../docs/panel.md): a thin terminal that draws what the host sends over USB serial
(`contracts/schemas/panel_frame.schema.json`), keeps its clocks running, and reports touches.

Board: ESP32-D0WD, 4 MB flash, 2.8" 320×240 ILI9341 (HSPI: MOSI 13, SCLK 14, CS 15, DC 2, backlight 21), XPT2046
resistive touch on its own bus (CLK 25, MISO 39, MOSI 32, CS 33, IRQ 36), CH340 USB serial.

## Build and flash

With [PlatformIO](https://platformio.org/):

```sh
pio run                              # build: .pio/build/cyd/firmware.bin
pio run -t upload                    # flash over USB (the board's auto-reset handles the bootloader)
```

Or build on one machine and flash on the one the panel is plugged into (`pip install esptool`):

```sh
esptool --chip esp32 --port /dev/ttyUSB0 --baud 460800 write-flash -z \
  0x1000 bootloader.bin 0x8000 partitions.bin 0xe000 boot_app0.bin 0x10000 firmware.bin
```

(`boot_app0.bin` is in PlatformIO's `framework-arduinoespressif32/tools/partitions/`.)

## Touch calibration

`TOUCH_X0..TOUCH_X1` / `TOUCH_Y0..TOUCH_Y1` in `src/main.cpp` map the touch controller's raw range to the screen. The defaults suit most
of these boards; if buttons register off-target, adjust them (a `log` frame per touch helps: add one in
`readTouch`).

## Speed

460800 baud by default (`-DPANEL_BAUD`); a cover (≤ 12 KB) takes about 0.4 s. Set `[panel] baud` to match if you
change it.
