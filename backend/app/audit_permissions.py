"""Verify, and where needed restrict, who can reach an audit directory or file.

Allowed: the account running the application, and on Windows also SYSTEM and Administrators.
Only the standard library is used (Windows access lists are read and set through ctypes).

`secure` returns True if it had to change the access list or mode. It raises PermissionError,
or another OSError, if access cannot be verified and restricted; the caller then writes nothing.
"""

import os
import re
import stat
from pathlib import Path

REPARSE_POINT = 0x400  # Windows: junctions, symbolic links and other redirections


def refuse_redirection(path: Path, *, directory: bool) -> os.stat_result:
    """The path itself must be a plain directory or a plain file with a single name."""
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & REPARSE_POINT:
        raise PermissionError(f"audit path is a link, which is not allowed: {path.name}")
    if directory and not stat.S_ISDIR(info.st_mode):
        raise NotADirectoryError(f"audit directory is not a directory: {path.name}")
    if not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
        raise PermissionError(f"audit file is a hard link or not a plain file: {path.name}")
    return info


if os.name != "nt":

    def secure(path: Path, *, directory: bool) -> bool:
        info = refuse_redirection(path, directory=directory)
        if info.st_uid != os.geteuid():
            raise PermissionError(f"audit path has another owner: {path.name}")
        wanted = 0o700 if directory else 0o600
        if not stat.S_IMODE(info.st_mode) & 0o077:
            return False
        os.chmod(path, wanted)
        if stat.S_IMODE(os.lstat(path).st_mode) & 0o077:
            raise PermissionError(f"audit path cannot be restricted: {path.name}")
        return True

else:
    import ctypes
    from ctypes import wintypes

    SYSTEM = "S-1-5-18"
    ADMINISTRATORS = "S-1-5-32-544"
    OWNER_RIGHTS = "S-1-3-4"

    _SE_FILE_OBJECT = 1
    _OWNER = 0x1
    _DACL = 0x4
    _PROTECTED_DACL = 0x80000000  # do not inherit from the parent
    _TOKEN_QUERY = 0x8
    _TOKEN_USER = 1

    _advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _pointer = ctypes.c_void_p
    _out = ctypes.POINTER(ctypes.c_void_p)

    def _declare(function, result, *arguments) -> None:
        function.restype = result
        function.argtypes = list(arguments)

    _declare(_kernel.GetCurrentProcess, wintypes.HANDLE)
    _declare(_kernel.CloseHandle, wintypes.BOOL, wintypes.HANDLE)
    _declare(_kernel.LocalFree, _pointer, _pointer)
    _declare(_advapi.OpenProcessToken, wintypes.BOOL, wintypes.HANDLE, wintypes.DWORD,
             ctypes.POINTER(wintypes.HANDLE))
    _declare(_advapi.GetTokenInformation, wintypes.BOOL, wintypes.HANDLE, ctypes.c_int, _pointer,
             wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    _declare(_advapi.ConvertSidToStringSidW, wintypes.BOOL, _pointer, ctypes.POINTER(wintypes.LPWSTR))
    _declare(_advapi.ConvertStringSidToSidW, wintypes.BOOL, wintypes.LPCWSTR, _out)
    _declare(_advapi.GetNamedSecurityInfoW, wintypes.DWORD, wintypes.LPCWSTR, ctypes.c_int,
             wintypes.DWORD, _out, _out, _out, _out, _out)
    _declare(_advapi.SetNamedSecurityInfoW, wintypes.DWORD, wintypes.LPWSTR, ctypes.c_int,
             wintypes.DWORD, _pointer, _pointer, _pointer, _pointer)
    _declare(_advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW, wintypes.BOOL, _pointer,
             wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(wintypes.LPWSTR), _pointer)
    _declare(_advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW, wintypes.BOOL,
             wintypes.LPCWSTR, wintypes.DWORD, _out, _pointer)
    _declare(_advapi.GetSecurityDescriptorDacl, wintypes.BOOL, _pointer,
             ctypes.POINTER(wintypes.BOOL), _out, ctypes.POINTER(wintypes.BOOL))

    def _check(success) -> None:
        if not success:
            raise ctypes.WinError(ctypes.get_last_error())

    def _sid_text(sid) -> str:
        text = wintypes.LPWSTR()
        _check(_advapi.ConvertSidToStringSidW(sid, ctypes.byref(text)))
        try:
            return text.value
        finally:
            _kernel.LocalFree(ctypes.cast(text, _pointer))

    def _full_sid(name: str) -> str:
        """Turn a two-letter alias such as BA, as used in access list text, into the full SID."""
        sid = ctypes.c_void_p()
        _check(_advapi.ConvertStringSidToSidW(name, ctypes.byref(sid)))
        try:
            return _sid_text(sid)
        finally:
            _kernel.LocalFree(sid)

    def current_user_sid() -> str:
        token = wintypes.HANDLE()
        _check(_advapi.OpenProcessToken(_kernel.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)))
        try:
            size = wintypes.DWORD()
            _advapi.GetTokenInformation(token, _TOKEN_USER, None, 0, ctypes.byref(size))
            buffer = ctypes.create_string_buffer(size.value)
            _check(_advapi.GetTokenInformation(token, _TOKEN_USER, buffer, size, ctypes.byref(size)))
            return _sid_text(ctypes.c_void_p.from_buffer(buffer))  # TOKEN_USER starts with the SID
        finally:
            _kernel.CloseHandle(token)

    def _read(path: Path) -> str:
        """The owner and access list in SDDL text form."""
        descriptor = ctypes.c_void_p()
        error = _advapi.GetNamedSecurityInfoW(
            str(path), _SE_FILE_OBJECT, _OWNER | _DACL, None, None, None, None, ctypes.byref(descriptor)
        )
        if error:
            raise ctypes.WinError(error)
        try:
            text = wintypes.LPWSTR()
            _check(_advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                descriptor, 1, _OWNER | _DACL, ctypes.byref(text), None))
            try:
                return text.value
            finally:
                _kernel.LocalFree(ctypes.cast(text, _pointer))
        finally:
            _kernel.LocalFree(descriptor)

    def _parse(sddl: str) -> tuple[str, str, list[str]]:
        """(owner SID, access list flags, SIDs that are granted something)."""
        match = re.fullmatch(r"O:(?P<owner>.+?)D:(?P<flags>[A-Z_]*)(?P<aces>(\([^()]*\))*)", sddl)
        if not match or "NO_ACCESS_CONTROL" in sddl:  # no list at all means everyone
            raise PermissionError("audit path has an access list that cannot be verified")
        granted = []
        for ace in re.findall(r"\(([^()]*)\)", match["aces"]):
            fields = ace.split(";")
            if fields[0] not in ("D", "OD", "XD"):  # anything that is not a denial grants
                granted.append(_full_sid(fields[5]))
        return _full_sid(match["owner"]), match["flags"], granted

    def _restrict(path: Path, user: str, *, directory: bool) -> None:
        inherit = "OICI" if directory else ""
        sddl = "D:P" + "".join(f"(A;{inherit};FA;;;{sid})" for sid in (SYSTEM, ADMINISTRATORS, user))
        descriptor = ctypes.c_void_p()
        _check(_advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, 1, ctypes.byref(descriptor), None))
        try:
            present, defaulted, dacl = wintypes.BOOL(), wintypes.BOOL(), ctypes.c_void_p()
            _check(_advapi.GetSecurityDescriptorDacl(
                descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)))
            error = _advapi.SetNamedSecurityInfoW(
                str(path), _SE_FILE_OBJECT, _DACL | _PROTECTED_DACL, None, None, dacl, None)
            if error:
                raise ctypes.WinError(error)
        finally:
            _kernel.LocalFree(descriptor)

    def secure(path: Path, *, directory: bool) -> bool:
        refuse_redirection(path, directory=directory)
        user = current_user_sid()
        trusted = {user, SYSTEM, ADMINISTRATORS, OWNER_RIGHTS}

        def problem() -> bool:
            owner, flags, granted = _parse(_read(path))
            if owner not in {user, SYSTEM, ADMINISTRATORS}:
                # An owner can rewrite the access list at will, so restricting it would be useless.
                raise PermissionError(f"audit path has an untrusted owner: {path.name}")
            unprotected = directory and "P" not in flags  # the parent could add access later
            return unprotected or not set(granted) <= trusted

        if not problem():
            return False
        _restrict(path, user, directory=directory)
        if problem():
            raise PermissionError(f"audit path cannot be restricted: {path.name}")
        return True
