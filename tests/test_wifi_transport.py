"""Exercise the actual C transport with POSIX loopback sockets and fake ESP-IDF events.

This tests application socket lifecycle, not radio association, ESP-IDF ABI or timing.
"""
from pathlib import Path
import socket
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
STUB = r"""
#pragma once
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
typedef int esp_err_t;
#define ESP_OK 0
typedef const char *esp_event_base_t;
extern const char wifi_base[], ip_base[];
#define WIFI_EVENT wifi_base
#define IP_EVENT ip_base
#define WIFI_EVENT_STA_DISCONNECTED 1
#define IP_EVENT_STA_GOT_IP 2
#define IP_EVENT_STA_LOST_IP 3
#define ESP_EVENT_ANY_ID -1
typedef struct { bool ip_changed; } ip_event_got_ip_t;
typedef void (*event_cb)(void *, esp_event_base_t, int32_t, void *);
esp_err_t esp_event_handler_register(esp_event_base_t, int32_t, event_cb, void *);
esp_err_t esp_event_loop_create_default(void);
esp_err_t esp_netif_init(void);
void *esp_netif_create_default_wifi_sta(void);
esp_err_t nvs_flash_init(void);
int64_t esp_timer_get_time(void);
typedef int wifi_init_config_t;
#define WIFI_INIT_CONFIG_DEFAULT() 0
typedef struct {
    struct {
        unsigned char ssid[32], password[64];
        struct { int authmode; } threshold;
    } sta;
} wifi_config_t;
#define WIFI_AUTH_WPA2_PSK 3
#define WIFI_STORAGE_RAM 1
#define WIFI_MODE_STA 1
#define WIFI_IF_STA 0
esp_err_t esp_wifi_init(const wifi_init_config_t *);
esp_err_t esp_wifi_set_storage(int);
esp_err_t esp_wifi_set_mode(int);
esp_err_t esp_wifi_set_config(int, wifi_config_t *);
esp_err_t esp_wifi_start(void);
esp_err_t esp_wifi_connect(void);
"""
HARNESS = r"""
#include "wifi_transport.h"
#include "stub.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <sys/select.h>
#include "lwip/sockets.h"

const char wifi_base[] = "wifi", ip_base[] = "ip";
static event_cb wifi_cb, ip_cb;
static int64_t now;
static int connect_calls;
esp_err_t esp_event_handler_register(esp_event_base_t base, int32_t id, event_cb cb, void *arg)
{
    (void)id; (void)arg;
    if (base == WIFI_EVENT) wifi_cb = cb;
    else ip_cb = cb;
    return ESP_OK;
}
esp_err_t esp_event_loop_create_default(void) { return ESP_OK; }
esp_err_t esp_netif_init(void) { return ESP_OK; }
void *esp_netif_create_default_wifi_sta(void) { return &now; }
esp_err_t nvs_flash_init(void) { return ESP_OK; }
int64_t esp_timer_get_time(void) { return now; }
esp_err_t esp_wifi_init(const wifi_init_config_t *c) { (void)c; return ESP_OK; }
esp_err_t esp_wifi_set_storage(int s) { assert(s == WIFI_STORAGE_RAM); return ESP_OK; }
esp_err_t esp_wifi_set_mode(int m) { assert(m == WIFI_MODE_STA); return ESP_OK; }
esp_err_t esp_wifi_set_config(int i, wifi_config_t *c)
{
    assert(i == WIFI_IF_STA && c->sta.threshold.authmode == WIFI_AUTH_WPA2_PSK);
    return ESP_OK;
}
esp_err_t esp_wifi_start(void) { return ESP_OK; }
esp_err_t esp_wifi_connect(void) { ++connect_calls; return ESP_OK; }

static int connect_host(void)
{
    int fd = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    assert(fd >= 0);
    struct sockaddr_in addr = {.sin_family = AF_INET, .sin_port = htons(LABDOCK_TCP_PORT),
                               .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    assert(connect(fd, (struct sockaddr *)&addr, sizeof addr) == 0);
    return fd;
}
static void wait_for_network(void)
{
    struct timeval delay = {.tv_sec = 0, .tv_usec = 1000};
    select(0, NULL, NULL, NULL, &delay);
}


static uint32_t wait_for_session(void)
{
    for (unsigned attempt = 0; attempt < 1000; ++attempt)
    {
        uint32_t session = wifi_transport_poll();
        if (session != 0) return session;
        wait_for_network();
    }
    return 0;
}

int main(void)

{
    uint8_t bytes[64] = {0};
    wifi_transport_init();
    assert(wifi_transport_poll() == 0 && connect_calls == 1);
    now += 2000000;
    assert(wifi_transport_poll() == 0 && connect_calls == 1); /* don't interrupt DHCP */
    ip_cb(NULL, IP_EVENT, IP_EVENT_STA_GOT_IP, NULL);
    assert(wifi_transport_poll() == 0); /* listener ready, USB remains active */
    int host = connect_host();
    uint32_t first = wait_for_session();
    assert(first != 0 && wifi_transport_read(bytes, sizeof bytes) == 0);
    /* Second client cannot replace the first. */
    int other = connect_host();
    bool rejected = false;

    for (unsigned attempt = 0; attempt < 1000; ++attempt)
    {
        assert(wifi_transport_poll() == first);

        fd_set readable;
        FD_ZERO(&readable);
        FD_SET(other, &readable);

        struct timeval timeout = {
            .tv_sec = 0,
            .tv_usec = 1000
        };

        if (select(other + 1, &readable, NULL, NULL, &timeout) > 0)
        {
            assert(recv(other, bytes, sizeof bytes, 0) == 0);
            rejected = true;
            break;
        }
    }

    assert(rejected);
    close(other);
    assert(send(host, "abc", 3, 0) == 3);
    int received = 0;
    for (unsigned attempt = 0; attempt < 1000 && received < 3; ++attempt)
    {
        received += wifi_transport_read(bytes + received, 3 - received);
        if (received < 3) wait_for_network();
    }
    assert(received == 3 && memcmp(bytes, "abc", 3) == 0);
    wifi_transport_write((const uint8_t *)"xyz", 3);
    assert(recv(host, bytes, sizeof bytes, 0) == 3 && memcmp(bytes, "xyz", 3) == 0);
    close(host);
    for (unsigned attempt = 0; attempt < 1000; ++attempt)
    {
        assert(wifi_transport_read(bytes, sizeof bytes) == 0);
        if (wifi_transport_poll() == 0) break;
        wait_for_network();
    }
    assert(wifi_transport_poll() == 0);
    host = connect_host();
    uint32_t second = wait_for_session();
    assert(second != 0 && second != first);
    wifi_cb(NULL, WIFI_EVENT, WIFI_EVENT_STA_DISCONNECTED, NULL);
    assert(wifi_transport_poll() == 0 && connect_calls == 2);
    assert(recv(host, bytes, sizeof bytes, 0) == 0);
    close(host);
    now += 2000000;
    ip_cb(NULL, IP_EVENT, IP_EVENT_STA_GOT_IP, NULL);
    assert(wifi_transport_poll() == 0);
    host = connect_host();
    uint32_t third = wait_for_session();
    assert(third != 0 && third != second);
    ip_event_got_ip_t changed = {.ip_changed = true};
    ip_cb(NULL, IP_EVENT, IP_EVENT_STA_GOT_IP, &changed);
    assert(wifi_transport_poll() == 0);
    assert(recv(host, bytes, sizeof bytes, 0) == 0);
    close(host);
    puts("PASS: optional TCP session, USB fallback, single client, disconnect, reconnect");
}
"""
with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp)
    (path / "stub.h").write_text(STUB)
    for header in ("esp_event.h", "esp_netif.h", "esp_timer.h", "esp_wifi.h", "nvs_flash.h"):
        (path / header).write_text('#include "stub.h"\n')
    (path / "lwip").mkdir()
    (path / "lwip/sockets.h").write_text(
        '#include <sys/socket.h>\n#include <netinet/in.h>\n#include <netinet/tcp.h>\n#include <unistd.h>\n'
        # Darwin uses TCP_KEEPALIVE for the idle time; ESP-IDF and Linux use TCP_KEEPIDLE.
        '#if defined(__APPLE__) && !defined(TCP_KEEPIDLE)\n'
        '#define TCP_KEEPIDLE TCP_KEEPALIVE\n#endif\n'
    )
    # Isolate from a developer's real, Git-ignored secrets.h.
    source = path / "wifi_transport.c"
    source.write_bytes((ROOT / "firmware/main/wifi_transport.c").read_bytes())
    (path / "wifi_transport.h").write_bytes((ROOT / "firmware/main/wifi_transport.h").read_bytes())
    flags = ["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(path)]
    # USB-only source must also compile with no ESP-IDF headers or credentials.
    subprocess.run(flags + ["-c", str(source), "-o", str(path / "usb.o")], check=True)
    (path / "secrets.h").write_text('#define LABDOCK_WIFI_SSID "test"\n'
                                    '#define LABDOCK_WIFI_PASSWORD "test-password"\n')
    (path / "test.c").write_text(HARNESS)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    subprocess.run(flags + [f"-DLABDOCK_TCP_PORT={port}", str(source), str(path / "test.c"),
                            "-o", str(path / "test")], check=True)
    subprocess.run([str(path / "test")], check=True, timeout=10)
