# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ELRS receiver: ELRS 4.1.0's rx_main on a simulated radio chip (TXSIM)."""

import sys

from chain import elrs
from chain.part import HOST, Part

part = Part()
part.listen()
sys.exit(elrs.launch("rx", part, {0: f"{HOST}:{part.ports['uart_in']}"}).wait())
