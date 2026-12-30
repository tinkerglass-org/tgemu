/* SPDX-License-Identifier: AGPL-3.0-or-later */
#pragma once
#define RTC_FAST_ATTR
#define RTC_NOINIT_ATTR __attribute__((section("rtc_noinit"), used))
