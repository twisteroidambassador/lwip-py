import contextlib
import errno as errno_module
import os
import warnings

from .ffi import ffi
from .defs import ErrorCode

class LwipError(Exception):
    pass


def check_ret(func: str, ret: int) -> int:
    """
    Check whether ret is equal to ERR_OK. If not, raise LwipError.

    Use this for non-socket LwIP functions that returns an error code ERR_*.

    :param func: the name of the function whose return value is being checked.
    :param ret: the return value.

    :returns: the original return value.
    """
    if ret != ErrorCode.ERR_OK:
        with contextlib.suppress(KeyError):
            ret = ErrorCode(ret)
        raise LwipError(f'{func} failed with return value {ret!r}')
    return ret


def clear_errno_before_invocation(
        function_name: str,
):
    """
    Issue a warning if LwIP errno is non-zero, and set it to 0.

    This is intended to be used before invoking an LwIP function that may set errno.
    """
    if (errno := ffi.errno):
        warnings.warn(
            f'errno {errno} not zero before function {function_name} invocation '
            f'({errno_module.errorcode.get(errno)} {os.strerror(errno)})',
            RuntimeWarning,
            stacklevel=4,
        )
    ffi.errno = 0


def get_errno() -> int:
    """
    Return LwIP's errno and set it to 0.
    
    :returns: the errno.
    """
    errno = ffi.errno
    ffi.errno = 0
    return errno


def check_ret_errno(
        function_name: str,
        function,
        *args,
        **kwargs
):
    """
    Check whether the return value of errno indicates error. If so, raise LwipError or OSError.

    Use this for socket LwIP functions that return <0 and set errno for errors.

    This method clears errno before invoking function(*args, **kwargs).

    :param function_name: the name of the function.
    :param function: the function itself.
    :param args: positional arguments.
    :param kwargs: named arguments.

    :returns: the original return value.
    """
    clear_errno_before_invocation(function_name)
    ret = function(*args, **kwargs)
    errno = get_errno()
    if errno:
        if ret < 0:
            raise OSError(errno, f'LwIP {function_name} returned {ret}, errno {errno}: {errno_module.errorcode.get(errno)} {os.strerror(errno)}')
        warnings.warn(
            f'function {function_name} returned {ret} but set errno to {errno} '
            f'({errno_module.errorcode.get(errno)} {os.strerror(errno)})',
            RuntimeWarning,
            stacklevel=3,
        )
    if ret < 0:
        raise LwipError(f'{function_name} returnd {ret}')
    return ret