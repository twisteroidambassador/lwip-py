"""
This module provides a selector implementation compatible with those in the selectors stdlib module.
"""

import selectors

from . import LwIP
from .defs import PollEvent


class LwipPollSelector(selectors._PollLikeSelector):
    """
    Selctor based on lwIP's poll(). API compatible with Python stdlib selectors module.
    """
    _EVENT_READ = PollEvent.POLLIN
    _EVENT_WRITE = PollEvent.POLLOUT

    def __init__(self, lwip_inst: LwIP):
        """
        Create a selector for sockets on this lwIP instance.

        Only sockets on this lwIP instance can be used.
        Native sockets, as well as sockets on other lwIP instances,
        are not supported.

        :param lwip_inst: the LwIP instance.
        """
        self._lwip = lwip_inst
        self._selector_cls = lwip_inst.poll
        super().__init__()