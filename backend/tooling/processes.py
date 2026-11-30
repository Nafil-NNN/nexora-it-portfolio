"""Run a command so that neither it nor anything it starts can outlive the call.

On Windows the process is created suspended, placed in a job object and only then allowed to
run, so every descendant belongs to the job. The job is terminated when the call ends, however
it ends, and closing the job (even by this process being killed) terminates it too.
Elsewhere a process group is used; that path is not tested.
"""

import os
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Outcome:
    returncode: int
    stragglers: int  # processes still running after the command itself had ended


class ProcessError(RuntimeError):
    pass


if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll")

    _CREATE_SUSPENDED = 0x4
    _KILL_ON_JOB_CLOSE = 0x2000
    _ACCOUNTING = 1
    _EXTENDED_LIMITS = 9

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimits), ("IoInfo", ctypes.c_uint64 * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class _Accounting(ctypes.Structure):
        _fields_ = [
            ("TotalUserTime", ctypes.c_int64), ("TotalKernelTime", ctypes.c_int64),
            ("ThisPeriodTotalUserTime", ctypes.c_int64),
            ("ThisPeriodTotalKernelTime", ctypes.c_int64),
            ("TotalPageFaultCount", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
            ("ActiveProcesses", wintypes.DWORD), ("TotalTerminatedProcesses", wintypes.DWORD),
        ]

    _kernel.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _kernel.SetInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _kernel.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
    _kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    _ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]

    def _active(job) -> int:
        info = _Accounting()
        if not _kernel.QueryInformationJobObject(
            job, _ACCOUNTING, ctypes.byref(info), ctypes.sizeof(info), None
        ):
            raise ProcessError("cannot query the job object")
        return info.ActiveProcesses

    def run(command: list[str], *, cwd: Path, env: dict[str, str], timeout: float) -> Outcome:
        job = _kernel.CreateJobObjectW(None, None)
        if not job:
            raise ProcessError("cannot create a job object")
        process = None
        try:
            limits = _ExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = _KILL_ON_JOB_CLOSE
            if not _kernel.SetInformationJobObject(
                job, _EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)
            ):
                raise ProcessError("cannot configure the job object")
            process = subprocess.Popen(command, cwd=cwd, env=env, creationflags=_CREATE_SUSPENDED)
            handle = wintypes.HANDLE(int(process._handle))
            if not _kernel.AssignProcessToJobObject(job, handle):
                process.kill()  # never let an uncontained process run
                raise ProcessError("cannot place the process in the job object")
            _ntdll.NtResumeProcess(handle)
            returncode = process.wait(timeout)
            # A process that is just ending can still be counted for a moment.
            deadline = time.monotonic() + 3
            while _active(job) and time.monotonic() < deadline:
                time.sleep(0.05)
            return Outcome(returncode, _active(job))
        finally:
            _kernel.TerminateJobObject(job, 1)
            deadline = time.monotonic() + 10
            while _active(job) and time.monotonic() < deadline:
                time.sleep(0.05)
            if process is not None:
                process.wait(10)
            _kernel.CloseHandle(job)

else:

    def run(command: list[str], *, cwd: Path, env: dict[str, str], timeout: float) -> Outcome:
        process = subprocess.Popen(command, cwd=cwd, env=env, start_new_session=True)
        try:
            returncode = process.wait(timeout)
            try:
                os.killpg(process.pid, 0)
                stragglers = 1
            except ProcessLookupError:
                stragglers = 0
            return Outcome(returncode, stragglers)
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(10)
