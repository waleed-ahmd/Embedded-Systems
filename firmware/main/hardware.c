#include "hardware.h"
#include "config.h"

#include "driver/gpio.h"
#include "esp_log.h"

static const char *TAG = "HARDWARE";

/*
 * Configure a GPIO pin as an LED output.
 * All LEDs use active-high logic.
 */
static esp_err_t configure_led(gpio_num_t pin)
{
    gpio_config_t config = {
        .pin_bit_mask = (1ULL << pin),
        .mode = GPIO_MODE_OUTPUT,
        .pull_up_en = GPIO_PULLUP_DISABLE,
        .pull_down_en = GPIO_PULLDOWN_DISABLE,
        .intr_type = GPIO_INTR_DISABLE
    };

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
     * Configure both occupancy switches as inputs.
     *
     * Internal pull-up resistors keep the inputs HIGH
     * when the switches are open.
     *
     * Pressed switch  = LOW  = equipment present.
     * Released switch = HIGH = equipment absent.
     */
    gpio_config_t switch_config = {
        .pin_bit_mask =
            (1ULL << BOARD_SWITCH_GPIO) |
            (1ULL << CABLE_SWITCH_GPIO),

        .mode = GPIO_MODE_INPUT,
        .pull_up_en = GPIO_PULLUP_ENABLE,
        .pull_down_en = GPIO_PULLDOWN_DISABLE,
        .intr_type = GPIO_INTR_DISABLE
    };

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
#if SIMULATE_SENSORS

    /*
     * Cycle through all four possible occupancy states.
     * This allows testing without physical switches.
     *
     * This temporary simulator assumes a single caller.
     */
    static const equipment_presence_t test_states[] = {
        {true,  true},
        {false, true},
        {false, false},
        {true,  false}
    };

    static unsigned int index = 0;

    const unsigned int state_count =
        sizeof(test_states) / sizeof(test_states[0]);

    equipment_presence_t presence = test_states[index];

    index = (index + 1U) % state_count;

    return presence;

#else

    /*
     * Read the physical switches using active-low logic.
     */
    equipment_presence_t presence = {
        .board_present =
            gpio_get_level(BOARD_SWITCH_GPIO) == 0,

        .cable_present =
            gpio_get_level(CABLE_SWITCH_GPIO) == 0
    };

    return presence;

#endif
}