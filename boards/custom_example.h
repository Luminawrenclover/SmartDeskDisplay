#pragma once
// Custom Board Template: Copy this file, adjust GPIO pins for your ESP32-S3 board,
// and add a matching [env:my-board] section in platformio.ini with:
//   -DBOARD_HEADER=\"custom_example.h\"
#define BOARD_NAME          "esp32-s3-custom"

#define BOOT_BTN_PIN        0
#define LCD_BL_PIN          7
#define LCD_BL_PIN_ALT      38
#define DEFAULT_BAT_ADC_PIN 1

#define LCD_SPI_HOST        SPI2_HOST
#define LCD_PIN_SCLK        12
#define LCD_PIN_MOSI        11
#define LCD_PIN_DC          9
#define LCD_PIN_CS          10
#define LCD_PIN_RST         8
#define LCD_WIDTH           240
#define LCD_HEIGHT          320

#define I2S_MIC_SCK         5
#define I2S_MIC_WS          4
#define I2S_MIC_SD          6

#define DEFAULT_SPK_BCLK    16
#define DEFAULT_SPK_LRC     15
#define DEFAULT_SPK_DIN     17
#define SPK_SD_PIN          3
#define SPK_GAIN_PIN        18
#define AUX_PWR_PIN         21
