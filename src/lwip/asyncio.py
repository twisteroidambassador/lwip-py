"""
This module provides an asyncio event loop implementation.
"""

import ast
import inspect
import socket
import textwrap
import types

from asyncio.constants import _SendfileMode
from asyncio.selector_events import BaseSelectorEventLoop, _SelectorSocketTransport

from . import LwIP
from .selector import LwipPollSelector


class _LwipSelectorSocketTransport(_SelectorSocketTransport):
    _sendfile_compatible = _SendfileMode.FALLBACK


class LwipSelectorEventLoop(BaseSelectorEventLoop):
    """
    An asyncio event loop that can use LwIP sockets.

    All network operations on this loop (streams, servers, transports, etc.)
    will use the specified LwIP instance.
    Subprocesses and signals are not supported.

    Note: `getaddrinfo` is not overridden on this loop,
    and still uses the operating system's `getaddrinfo`.

    In general, this loop should be run in a separate thread.
    Remember to use `asyncio.run_coroutine_threadsafe` and `loop.call_soon_threadsafe`
    if interacting with this loop from a different thread.
    """

    def __init__(self, lwip_inst: LwIP) -> None:
        """
        Create an event loop for sockets on this lwIP instance.

        Only sockets on this lwIP instance can be used.
        Native sockets, as well as sockets on other lwIP instances,
        are not supported.

        :param lwip_inst: the LwIP instance.
        """
        self._lwip = lwip_inst
        selector = LwipPollSelector(lwip_inst)
        super().__init__(selector)
    
    def _make_self_pipe(self):
        self._ssock, self._csock = self._lwip.socketpair(socket.AF_INET, socket.SOCK_STREAM, blocking=False)
        # disable nagle's algorithm on these sockets,
        # otherwise loop may not wake up for hundreds of milliseconds (TCP_FAST_INTERVAL)
        self._ssock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._csock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._internal_fds += 1
        self._add_reader(self._ssock.fileno(), self._read_from_self)

    # Note: Code below will rewrite some inherited methods of this class.


class _AsyncioClassMethodsRewriter(ast.NodeTransformer):
    def __init__(self) -> None:
        super().__init__()
        self.replaced_socket = False
        self.replaced_transport = False

    def visit_Attribute(self, node: ast.Attribute):
        """
        Rewrite any `socket.socket` calls to `self._lwip.socket`.
        """
        self.generic_visit(node)
        if (
            isinstance(node.value, ast.Name)
            and node.value.id == 'socket'
            and node.attr == 'socket'
        ):
            self.replaced_socket = True
            return ast.copy_location(
                ast.Attribute(
                    value = ast.Attribute(
                        value=ast.Name(id='self', ctx=ast.Load()),
                        attr='_lwip',
                        ctx=ast.Load(),
                    ),
                    attr='socket',
                    ctx=ast.Load(),
                ),
                node,
            )
        return node

    def visit_Name(self, node: ast.Name):
        """
        Rewrite any `_SelectorSocketTransport` calls to `_LwipSelectorSocketTransport`.
        """
        self.generic_visit(node)
        if node.id == '_SelectorSocketTransport':
            self.replaced_transport = True
            return ast.copy_location(
                ast.Name(
                    id='_LwipSelectorSocketTransport',
                    ctx=ast.Load(),
                ),
                node,
            )
        return node


def _rewrite_method(original, method_name):
    """
    Take a method, replace calls to native socket objects with LwIP ones.

    :returns: If something was replaced, return the rewritten method object. Otherwise, return None.
    """
    source = textwrap.dedent(inspect.getsource(original))
    tree = ast.parse(source)

    rewriter = _AsyncioClassMethodsRewriter()
    rewriter.visit(tree)

    if not rewriter.replaced_socket or rewriter.replaced_transport:
        return None

    ast.fix_missing_locations(tree)
    namespace = original.__globals__.copy()
    if rewriter.replaced_transport:
        namespace['_LwipSelectorSocketTransport'] = _LwipSelectorSocketTransport

    code = compile(tree, f'<{method_name}, rewritten from {original.__code__.co_filename}>', 'exec')
    exec(code, namespace)
    rewritten = namespace[original.__name__]

    rewritten.__defaults__ = original.__defaults__
    rewritten.__kwdefaults__ = original.__kwdefaults__
    rewritten.__annotations__ = original.__annotations__

    return rewritten


def _attach_rewritten_class_methods(target_class):
    """
    Go through `target_class`'s parent classes' methods,
    replace all calls to native socket objects with LwIP ones,
    and attach rewritten methods to `target_class`.
    """
    for cls in target_class.__mro__[1:-1]:  # skip itself and object
        for name, member in cls.__dict__.items():
            if isinstance(member, types.FunctionType):
                rewritten = _rewrite_method(member, f'{cls.__name__}.{name}')
                if rewritten is not None:
                    setattr(target_class, name, rewritten)


_attach_rewritten_class_methods(LwipSelectorEventLoop)