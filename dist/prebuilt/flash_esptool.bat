@echo off
REM Flash prebuilt AuroraRelay firmware (ESP32 DevKit, 4MB flash). Usage: flash_esptool.bat COM3
set PORT=%~1
if "%PORT%"=="" set PORT=COM3
esptool.py --chip esp32 --port %PORT% --baud 921600 write_flash --flash_mode dio --flash_freq 40m --flash_size 4MB 0x1000 bootloader.bin 0x8000 partitions.bin 0x10000 firmware.bin
pause
