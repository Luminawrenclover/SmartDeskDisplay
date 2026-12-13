#pragma once
// Board Profile: ESP32-S3-DevKitC-1 + ST7789 (240x320) + INMP441 + MAX98357A
#define BOARD_NAME          "esp32-s3-devkitc-1"

// 按键与背光
#define BOOT_BTN_PIN        0
#define LCD_BL_PIN          7    // 屏幕物理背光引脚 (GPIO 7)
#define LCD_BL_PIN_ALT      38   // 备用背光引脚
#define DEFAULT_BAT_ADC_PIN 1    // 电池电压采集 (ADC1 通道，默认 GPIO 1)

// ST7789 LCD SPI 引脚
#define LCD_SPI_HOST        SPI2_HOST
#define LCD_PIN_SCLK        12
#define LCD_PIN_MOSI        11
#define LCD_PIN_DC          9
#define LCD_PIN_CS          10
#define LCD_PIN_RST         8
#define LCD_WIDTH           240
#define LCD_HEIGHT          320

// INMP441 麦克风 (I2S_NUM_0)
#define I2S_MIC_SCK         5
#define I2S_MIC_WS          4
#define I2S_MIC_SD          6

// MAX98357A 功放 (I2S_NUM_1)
#define DEFAULT_SPK_BCLK    16
#define DEFAULT_SPK_LRC     15
#define DEFAULT_SPK_DIN     17
#define SPK_SD_PIN          3    // MAX98357A 硬件静音与待机控制引脚
#define SPK_GAIN_PIN        18   // MAX98357A GAIN 增益脚
#define AUX_PWR_PIN         21   // 备用 3.3V 供电脚
