/* SPDX-License-Identifier: AGPL-3.0-or-later */
#pragma once
#include <arpa/inet.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <stdlib.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <unistd.h>
int sim_socket(int, int, int);
#define socket sim_socket
static inline uint16_t sim_htons(uint16_t port) {
    const char *env = port == 14550   ? getenv("SIM_TELEMETRY_PORT")
                      : port == 14560 ? getenv("SIM_PICTURE_PORT")
                      : port == 14561 ? getenv("SIM_STATE_PORT")
                                      : NULL;
    return htons(env ? (uint16_t)atoi(env) : port);
}
#define htons sim_htons
