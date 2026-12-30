"""Local directory checks and non-replacing publication for STDF files and extracts."""

import os
from collections.abc import Callable
from pathlib import Path


def _local_drive(path: Path) -> bool:
    if path.drive.startswith("\\\\"):
        return False
    if os.name == "nt":
        from ctypes import windll

        # Removable, fixed and RAM drives. Mapped network drives also have drive letters.
        return windll.kernel32.GetDriveTypeW(path.anchor) in (2, 3, 6)
    return True


def local_directory(path: Path) -> Path | None:
    """Reject network locations and known sync roots, including through directory links."""
    path = path.absolute()
    if not _local_drive(path):
        return None
    directory = path.resolve()
    if not _local_drive(directory):
        return None
    roots = [Path(value).resolve() for key in ("OneDrive", "OneDriveCommercial", "OneDriveConsumer")
             if (value := os.getenv(key))]
    for candidate in (path, directory):
        if any(candidate.is_relative_to(root) for root in roots):
            return None
        if any(part.casefold().startswith(("onedrive", "dropbox", "google drive", "icloud drive"))
               for part in candidate.parts):
            return None
    return directory if directory.is_dir() else None


def _windows_file_permissions(staged: Path, directory: Path) -> None:
    """Apply the destination's new-file permissions, not those of the private staging folder."""
    from ctypes import WinDLL, WinError, byref, create_string_buffer, get_last_error
    from ctypes.wintypes import DWORD, HANDLE
    from msvcrt import get_osfhandle
    from tempfile import TemporaryFile

    kernel = WinDLL("kernel32", use_last_error=True)
    security = WinDLL("advapi32", use_last_error=True)
    file_persistent_acls = 0x0008
    dacl_security_information = 0x0004
    auto_inherit_request = 0x0100

    # An empty delete-on-close file lets Windows resolve file-only and creator-specific rules.
    with TemporaryFile(dir=directory) as sample:
        handle = HANDLE(get_osfhandle(sample.fileno()))
        flags = DWORD()
        if not kernel.GetVolumeInformationByHandleW(handle, None, 0, None, None, byref(flags), None, 0):
            raise WinError(get_last_error())
        if not flags.value & file_persistent_acls:
            return
        read_security = security.GetKernelObjectSecurity
        size = DWORD()
        read_security(handle, dacl_security_information, None, 0, byref(size))
        if not size.value:
            raise WinError(get_last_error())
        descriptor = create_string_buffer(size.value)
        if not read_security(handle, dacl_security_information, descriptor, len(descriptor), byref(size)):
            raise WinError(get_last_error())

    # SetNamedSecurityInfo would recalculate inheritance from the *staging* directory.
    if not security.SetSecurityDescriptorControl(descriptor, auto_inherit_request, auto_inherit_request):
        raise WinError(get_last_error())
    if not security.SetFileSecurityW(str(staged), dacl_security_information, descriptor):
        raise WinError(get_last_error())


def publish_new(staged: Path, target: Path, *, final_check: Callable[[], None]) -> None:
    """Publish a completed file on the same volume, even if a competing writer races us."""
    if os.name == "nt":
        _windows_file_permissions(staged, target.parent)
    final_check()
    if os.name == "nt":
        staged.rename(target)
    else:
        os.link(staged, target)
