/* SPDX-License-Identifier: AGPL-3.0-or-later */
#ifndef TGEMU_PROPERTIES_H
#define TGEMU_PROPERTIES_H
#define PROP_NAME_MAX  32
#define PROP_VALUE_MAX 92
int __system_property_get(const char *name, char *value);
int __system_property_set(const char *name, const char *value);
#endif
