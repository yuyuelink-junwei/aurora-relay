Prebuilt AuroraRelay firmware for ESP32 DevKit (4MB flash).
Flash with: pip install esptool && python -m esptool --chip esp32 --port COM3 --baud 921600 write_flash --flash_mode dio --flash_freq 40m --flash_size 4MB 0x1000 bootloader.bin 0x8000 partitions.bin 0x10000 firmware.bin
Or run flash_esptool.bat COM3 on Windows.
