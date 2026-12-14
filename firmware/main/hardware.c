#include "hardware.h"
#include "config.h"

#include "driver/gpio.h"
#include "esp_log.h"

const gpio_num_t switch_pins[ITEM_COUNT] = {B01_SWITCH_GPIO, B02_SWITCH_GPIO, B03_SWITCH_GPIO,
                                            C01_SWITCH_GPIO, C02_SWITCH_GPIO, C03_SWITCH_GPIO};

static const char *TAG = "HARDWARE";

/*
 * Configure a GPIO pin as an LED output.
 * All LEDs use active-high logic.
 */
static esp_err_t configure_led(gpio_num_t pin)
{
    gpio_config_t config = {.pin_bit_mask = (1ULL << pin),
                            .mode = GPIO_MODE_OUTPUT,
                            .pull_up_en = GPIO_PULLUP_DISABLE,
                            .pull_down_en = GPIO_PULLDOWN_DISABLE,
                            .intr_type = GPIO_INTR_DISABLE};

    esp_err_t result = gpio_config(&config);

    if (result != ESP_OK)
    {
        return result;
    }

    /* Start with the LED switched off. */
    return gpio_set_level(pin, 0);
}

esp_err_t hardware_init(void)
{
    ESP_LOGI(TAG, "Initialising station hardware");

#if USE_GREEN_LED
    ESP_ERROR_CHECK(configure_led(LED_GREEN_GPIO));
#endif

#if USE_AMBER_LED
    ESP_ERROR_CHECK(configure_led(LED_AMBER_GPIO));
#endif

#if USE_RED_LED
    ESP_ERROR_CHECK(configure_led(LED_RED_GPIO));
#endif

#if !SIMULATE_SENSORS

    /*
     * Configure all occupancy switches as inputs.
     *
     * Internal pull-up resistors keep the inputs HIGH
     * when the switches are open.
     *
     * Pressed switch  = LOW  = equipment present.
     * Released switch = HIGH = equipment absent.
     */
    gpio_config_t switch_config = {.pin_bit_mask = 0,

                                   .mode = GPIO_MODE_INPUT,
                                   .pull_up_en = GPIO_PULLUP_ENABLE,
                                   .pull_down_en = GPIO_PULLDOWN_DISABLE,
                                   .intr_type = GPIO_INTR_DISABLE};

    for (int i = 0; i < ITEM_COUNT; ++i)
    {
        switch_config.pin_bit_mask |= 1ULL << switch_pins[i];
    }
    ESP_ERROR_CHECK(gpio_config(&switch_config));

#else

    ESP_LOGW(TAG, "Running with simulated sensors");

#endif

    ESP_LOGI(TAG, "Hardware initialisation complete");

    return ESP_OK;
}

esp_err_t hardware_set_led(station_led_t led, bool enabled)
{
    gpio_num_t pin;
    bool available;

    /*
     * Translate the logical LED identifier into
     * its configured physical GPIO pin.
     */
    switch (led)
    {
    case LED_GREEN:
        pin = LED_GREEN_GPIO;
        available = USE_GREEN_LED;
        break;

    case LED_AMBER:
        pin = LED_AMBER_GPIO;
        available = USE_AMBER_LED;
        break;

    case LED_RED:
        pin = LED_RED_GPIO;
        available = USE_RED_LED;
        break;

    default:
        return ESP_ERR_INVALID_ARG;
    }

    /* Do not access LEDs that are not enabled. */
    if (!available)
    {
        return ESP_ERR_NOT_SUPPORTED;
    }

    return gpio_set_level(pin, enabled ? 1 : 0);
}

equipment_presence_t hardware_read_presence(void)
{
    equipment_presence_t presence = {0};
#if SIMULATE_SENSORS
    /* One deterministic demo: two students collect and return to swapped bays. */
    static unsigned step = 0;
    for (int i = 0; i < ITEM_COUNT; ++i)
    {
        presence.present[i] = true;
    }
    if (step >= 3 && step < 10)
    {
        presence.present[ITEM_B01] = presence.present[ITEM_C01] = false;
    }
    if (step >= 6 && step < 8)
    {
        presence.present[ITEM_B02] = presence.present[ITEM_C02] = false;
    }
    if (step < 11)
    {
        ++step;
    }
#else
    for (int i = 0; i < ITEM_COUNT; ++i)
    {
        presence.present[i] = gpio_get_level(switch_pins[i]) == 0;
    }
#endif
    return presence;
}
