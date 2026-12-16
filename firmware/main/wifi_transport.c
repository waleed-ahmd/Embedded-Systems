#include "wifi_transport.h"

/* USB-only is the default, with no network initialization or credentials. */
#if __has_include("secrets.h")
#include "secrets.h"

#include <stdbool.h>
#include <stdatomic.h>
#include <errno.h>
#include <fcntl.h>
#include "esp_event.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "nvs_flash.h"
#include "lwip/sockets.h"

#ifndef LABDOCK_TCP_PORT
#define LABDOCK_TCP_PORT 5555
#endif
#define RETRY_US 1000000LL

_Static_assert(sizeof(LABDOCK_WIFI_SSID) > 1 && sizeof(LABDOCK_WIFI_SSID) <= 33,
               "Wi-Fi SSID must contain 1-32 bytes");
_Static_assert(sizeof(LABDOCK_WIFI_PASSWORD) >= 9 && sizeof(LABDOCK_WIFI_PASSWORD) <= 64,
               "Use a WPA2 passphrase of 8-63 bytes");

/* ESP-IDF event callbacks and the communication task can run concurrently.
 * The callback only reports changes; the communication task owns all sockets. */
static atomic_bool has_ip;
static atomic_bool reconnect_requested;
static atomic_uint disconnects;
static unsigned seen_disconnects;
static bool enabled;
static int listener = -1;
static int client = -1;
static uint32_t session;
static int64_t next_connect_us;
static int64_t next_listen_us;

static void close_socket(int *fd)
{
    if (*fd >= 0)
    {
        close(*fd);
        *fd = -1;
    }
}

static void network_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    (void)arg;
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED)
    {
        atomic_store(&has_ip, false);
        atomic_fetch_add(&disconnects, 1);
        atomic_store(&reconnect_requested, true);
    }
    else if (base == IP_EVENT && id == IP_EVENT_STA_LOST_IP)
    {
        atomic_store(&has_ip, false);
        atomic_fetch_add(&disconnects, 1);
    }
    else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP)
    {
        /* Recreate the sockets if DHCP assigns a new address. */
        const ip_event_got_ip_t *event = data;
        if (event && event->ip_changed)
        {
            atomic_fetch_add(&disconnects, 1);
        }
        atomic_store(&has_ip, true);
    }
}

void wifi_transport_init(void)
{
    /* Do not erase NVS or reset the station if Wi-Fi initialization fails.
     * The USB link will remain available. Credentials are kept in RAM by Wi-Fi. */
    if (nvs_flash_init() != ESP_OK || esp_netif_init() != ESP_OK ||
        esp_event_loop_create_default() != ESP_OK || !esp_netif_create_default_wifi_sta())
    {
        return;
    }
    wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    wifi_config_t config = {
        .sta = {
            .ssid = LABDOCK_WIFI_SSID,
            .password = LABDOCK_WIFI_PASSWORD,
            .threshold.authmode = WIFI_AUTH_WPA2_PSK,
        },
    };
    if (esp_wifi_init(&init) != ESP_OK ||
        esp_event_handler_register(WIFI_EVENT, WIFI_EVENT_STA_DISCONNECTED, network_event, NULL) != ESP_OK ||
        esp_event_handler_register(IP_EVENT, ESP_EVENT_ANY_ID, network_event, NULL) != ESP_OK ||
        esp_wifi_set_storage(WIFI_STORAGE_RAM) != ESP_OK ||
        esp_wifi_set_mode(WIFI_MODE_STA) != ESP_OK ||
        esp_wifi_set_config(WIFI_IF_STA, &config) != ESP_OK ||
        esp_wifi_start() != ESP_OK)
    {
        return;
    }
    atomic_store(&reconnect_requested, true);
    enabled = true;
}

static bool nonblocking(int fd)
{
    return fcntl(fd, F_SETFL, O_NONBLOCK) == 0;
}

static void start_listener(void)
{
    int fd = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (fd < 0)
    {
        return;
    }
    int yes = 1;
    struct sockaddr_in address = {
        .sin_family = AF_INET,
        .sin_port = htons(LABDOCK_TCP_PORT),
        .sin_addr.s_addr = htonl(INADDR_ANY),
    };
    if (setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof yes) != 0 ||
        !nonblocking(fd) || bind(fd, (struct sockaddr *)&address, sizeof address) != 0 ||
        listen(fd, 1) != 0)
    {
        close(fd);
        return;
    }
    listener = fd;
}

uint32_t wifi_transport_poll(void)
{
    if (!enabled)
    {
        return 0;
    }
    unsigned changes = atomic_load(&disconnects);
    if (changes != seen_disconnects)
    {
        seen_disconnects = changes;
        close_socket(&client);
        close_socket(&listener);
    }
    int64_t now = esp_timer_get_time();
    if (!atomic_load(&has_ip))
    {
        /* Throttle reconnect requests; never wait for association or DHCP. */
        if (now >= next_connect_us && atomic_exchange(&reconnect_requested, false))
        {
            next_connect_us = now + RETRY_US;
            if (esp_wifi_connect() != ESP_OK)
            {
                atomic_store(&reconnect_requested, true);
            }
        }
        return 0;
    }
    if (listener < 0 && now >= next_listen_us)
    {
        next_listen_us = now + RETRY_US;
        start_listener();
    }
    if (listener >= 0)
    {
        int fd = accept(listener, NULL, NULL);
        if (fd >= 0)
        {
            /* Only one dashboard or CLI owns the TCP session. Reject extra clients.
             * Keepalive also releases a client that disappears without a FIN. */
            int yes = 1, idle = 5, interval = 2, count = 3;
            if (client >= 0 || !nonblocking(fd) ||
                setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &yes, sizeof yes) != 0 ||
                setsockopt(fd, SOL_SOCKET, SO_KEEPALIVE, &yes, sizeof yes) != 0 ||
                setsockopt(fd, IPPROTO_TCP, TCP_KEEPIDLE, &idle, sizeof idle) != 0 ||
                setsockopt(fd, IPPROTO_TCP, TCP_KEEPINTVL, &interval, sizeof interval) != 0 ||
                setsockopt(fd, IPPROTO_TCP, TCP_KEEPCNT, &count, sizeof count) != 0)
            {
                close(fd);
            }
            else
            {
                client = fd;
                if (++session == 0)
                {
                    ++session; /* reserve zero for UART */
                }
            }
        }
        else if (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR)
        {
            close_socket(&listener); /* retry on a subsequent poll */
        }
    }
    return client >= 0 ? session : 0;
}

int wifi_transport_read(uint8_t *buf, size_t capacity)
{
    if (client < 0)
    {
        return 0;
    }
    int n = recv(client, buf, capacity, 0);
    if (n > 0)
    {
        return n;
    }
    if (n == 0 || (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR))
    {
        close_socket(&client);
    }
    return 0;
}

void wifi_transport_write(const uint8_t *buf, size_t length)
{
    if (client >= 0)
    {
        /* No infinite send retries or unbounded output buffers. A slow or lost
         * client is disconnected, not allowed to delay ACK/event queue draining.
         * A partial frame is never resumed in a different TCP session. */
        int n = send(client, buf, length, 0);
        if (n < 0 || (size_t)n != length)
        {
            close_socket(&client);
        }
    }
}

#else
void wifi_transport_init(void) {}
uint32_t wifi_transport_poll(void) { return 0; }
int wifi_transport_read(uint8_t *buf, size_t capacity)
{
    (void)buf;
    (void)capacity;
    return 0;
}
void wifi_transport_write(const uint8_t *buf, size_t length)
{
    (void)buf;
    (void)length;
}
#endif
