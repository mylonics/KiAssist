"""Runs one netlist in the ngspice library that KiCad comes with.

This is a program of its own: ngspice can crash, hang, or end the process it
is in, and must never do that to KiAssist.  It needs nothing but Python, so
that it starts quickly:  ``ngspice_worker.py JOB.json RESULT.json``.
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
from typing import Any, Dict, List


class _Complex(ctypes.Structure):
    _fields_ = [("re", ctypes.c_double), ("im", ctypes.c_double)]


class _Vector(ctypes.Structure):
    """``vector_info`` of ngspice's ``sharedspice.h``."""

    _fields_ = [
        ("name", ctypes.c_char_p), ("type", ctypes.c_int), ("flags", ctypes.c_short),
        ("real", ctypes.POINTER(ctypes.c_double)), ("complex", ctypes.POINTER(_Complex)), ("length", ctypes.c_int),
    ]


_SAY = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p)
_EXIT = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int, ctypes.c_bool, ctypes.c_bool, ctypes.c_int, ctypes.c_void_p)


def run(job: Dict[str, Any], result_path: str) -> None:
    """Run *job* and write what came out to *result_path*.

    The job has the ``library``, its ``code_models``, the lines of the
    ``netlist``, the ``command`` of the analysis, the ``vectors`` wanted (all
    when empty) and ``max_points``.
    """
    messages: List[str] = []

    def write(**found: Any) -> None:
        with open(result_path, "w", encoding="utf-8") as file:
            json.dump({"messages": messages, **found}, file)

    def say(text: bytes, _number: int, _data: Any) -> int:
        messages.append(text.decode("utf-8", "replace"))
        return 0

    def leave(*_: Any) -> int:
        # ngspice cannot go on after this, and returning to it may crash.
        write(stopped=True)
        os._exit(0)

    ngspice = ctypes.CDLL(job["library"])
    ngspice.ngSpice_Command.argtypes = [ctypes.c_char_p]
    ngspice.ngSpice_CurPlot.restype = ctypes.c_char_p
    ngspice.ngSpice_AllVecs.argtypes = [ctypes.c_char_p]
    ngspice.ngSpice_AllVecs.restype = ctypes.POINTER(ctypes.c_char_p)
    ngspice.ngGet_Vec_Info.argtypes = [ctypes.c_char_p]
    ngspice.ngGet_Vec_Info.restype = ctypes.POINTER(_Vector)

    # Python must keep these for as long as ngspice may call them.
    callbacks = _SAY(say), _SAY(lambda *_: 0), _EXIT(leave)
    ngspice.ngSpice_Init(*callbacks, None, None, None, None)

    def command(text: str) -> None:
        ngspice.ngSpice_Command(text.encode("utf-8"))

    # Questions would wait for an answer forever.
    for setting in ("set noaskquit", "set nomoremode", "set ngbehavior=ltpsa"):
        command(setting)
    for path in job["code_models"]:
        command(f"codemodel '{path}'")
    messages.clear()

    lines = [line.encode("utf-8") for line in job["netlist"]]
    ngspice.ngSpice_Circ((ctypes.c_char_p * (len(lines) + 1))(*lines, None))
    command(job["command"])

    plot = (ngspice.ngSpice_CurPlot() or b"").decode("utf-8", "replace")
    wanted = set(job["vectors"])
    vectors: Dict[str, List[Any]] = {}
    names = ngspice.ngSpice_AllVecs(plot.encode("utf-8"))
    index = 0
    while names and names[index]:
        name = names[index]
        index += 1
        key = name.decode("utf-8", "replace").lower()
        if wanted and key not in wanted:
            continue
        found = ngspice.ngGet_Vec_Info(name)
        if not found:
            continue
        vector = found.contents
        if vector.length > job["max_points"]:
            write(plot=plot, too_long=vector.length)
            return
        if vector.real:
            vectors[key] = vector.real[:vector.length]
        elif vector.complex:
            vectors[key] = [[value.re, value.im] for value in vector.complex[:vector.length]]
    write(plot=plot, vectors=vectors)


def main(arguments: List[str]) -> int:
    job_path, result_path = arguments
    with open(job_path, encoding="utf-8") as file:
        job = json.load(file)
    # ngspice also runs a .spiceinit of the user, from here or from home.
    folder = os.path.dirname(os.path.abspath(job_path))
    os.environ["HOME"] = os.environ["USERPROFILE"] = folder
    os.chdir(folder)
    run(job, result_path)
    sys.stdout.flush()
    # Skip the clean-up of the library, which has nothing left to do.
    os._exit(0)


if __name__ == "__main__":
    main(sys.argv[1:])
